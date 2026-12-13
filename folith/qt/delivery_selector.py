"""Delivery outputs as a content × format matrix (#759).

The old selector had one row per *file key* (eleven unrelated switches), a
preset segmented control and a duplicated summary.  The redesign has:

* one row per **content** (plain translation / bilingual / notes / source
  format) and one column per **format** (DOCX / PDF / EPUB), so "which
  translations, in which formats" reads as a structure instead of a list;
* a cell with no backend capability shows *why* instead of a grey checkbox
  (and the reason is in the accessible description too);
* language assets as one row of format-coloured chips;
* exactly one summary line (at the bottom, next to the start action).

It also remembers the user's last selection in the client preferences so a new
task starts from it (an old task keeps its own saved ``delivery_config``).
"""
from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from . import components, i18n, preferences, style, theme
from .delivery_summary import DeliverySummaryRow

#: (row key, translated title)
_CONTENT_ROWS = (
    ("plain", "纯译文"),
    ("bilingual", "双语对照"),
    ("annotate", "标记术语与翻译难点"),
    ("original", "保留原格式"),
)
_FORMATS = ("DOCX", "PDF", "EPUB", "MD")

#: Cells the backend can actually produce: (content, format) -> delivery key.
_CELL_KEYS: dict[tuple[str, str], str] = {
    ("plain", "DOCX"): "deliver_plain_docx",
    ("plain", "PDF"): "deliver_pdf",
    ("plain", "EPUB"): "deliver_epub",
    ("bilingual", "DOCX"): "deliver_bilingual_docx",
    ("bilingual", "EPUB"): "deliver_bilingual_epub",
    ("annotate", "DOCX"): "enable_annotate",
    ("original", "DOCX"): "deliver_original_docx",
    ("original", "PDF"): "deliver_original_pdf",
    ("original", "MD"): "deliver_markdown",
}

#: Format-only reasons for cells with no backend capability at all.
_CELL_REASONS: dict[tuple[str, str], str] = {
    ("bilingual", "PDF"): "双语 PDF 暂无导出能力。",
    ("annotate", "PDF"): "术语与难点标注目前只在双语 DOCX 中提供。",
    ("annotate", "EPUB"): "术语与难点标注目前只在双语 DOCX 中提供。",
    ("original", "EPUB"): "暂不支持写回 EPUB 原格式；可导出纯译文 EPUB。",
    ("plain", "MD"): "Markdown 原格式写回单语源文；纯译文请选 DOCX、EPUB 或 PDF。",
    ("bilingual", "MD"): "Markdown 原格式是单语写回，不提供双语排版。",
    ("annotate", "MD"): "术语与难点标注目前只在双语 DOCX 中提供。",
}

#: Experimental matrix cells carry a visible hint and stay off by default.
_EXPERIMENTAL_KEYS: frozenset[str] = frozenset({"deliver_bilingual_epub"})

#: Language assets: one chip per format the backend can produce.
_ASSETS = (
    ("deliver_terms_xlsx", "术语表", "XLSX"),
    ("deliver_tbx", "标准术语库", "TBX"),
    ("deliver_tmx", "翻译记忆", "TMX"),
    ("deliver_jsonl", "结构化数据", "JSONL"),
)

_ALL_KEYS = ("deliver_plain_docx", "deliver_pdf", "deliver_epub",
             "deliver_bilingual_docx", "deliver_bilingual_epub", "enable_annotate",
             "deliver_original_docx", "deliver_original_pdf", "deliver_markdown",
             "deliver_terms_xlsx", "deliver_tbx", "deliver_tmx", "deliver_jsonl")


def source_reasons(*, is_pdf: bool, is_docx: bool,
                   is_markdown: bool | None = None) -> dict[str, str]:
    """Why a source-type-specific product is unavailable (kept for old callers)."""
    reasons: dict[str, str] = {}
    if not is_pdf:
        reasons["deliver_original_pdf"] = i18n.tr('仅 PDF 原文支持原版式 PDF。')
    if not is_docx:
        reasons["deliver_original_docx"] = i18n.tr('仅 DOCX 任务可用：需要原 DOCX 文件作为写回基础。')
    if is_markdown is False:
        reasons["deliver_markdown"] = i18n.tr('仅 Markdown 任务可用：需要 .md 源文件作为结构基础。')
    return reasons


def _structural_reason(content: str, fmt: str, *, is_pdf: bool, is_docx: bool,
                       is_markdown: bool = True) -> str:
    """Why this cell cannot be produced for *this* source (empty = available)."""
    if (content, fmt) in _CELL_REASONS:
        return i18n.tr(_CELL_REASONS[(content, fmt)])
    if (content, fmt) == ("original", "DOCX") and not is_docx:
        return i18n.tr('仅 DOCX 任务可用：需要原 DOCX 文件作为写回基础。')
    if (content, fmt) == ("original", "PDF") and not is_pdf:
        return i18n.tr('仅 PDF 原文支持原版式 PDF。')
    if (content, fmt) == ("original", "MD") and not is_markdown:
        return i18n.tr('仅 Markdown 任务可用：需要 .md 源文件作为结构基础。')
    return ""


def _hairline(parent: QWidget | None = None) -> QFrame:
    rule = QFrame(parent)
    rule.setObjectName("hairline")
    rule.setFixedHeight(1)
    return rule


class _Cell(QWidget):
    """One matrix cell: a checkbox when available, a reason label otherwise."""

    def __init__(self, key: str, title: str, fmt: str, parent=None) -> None:
        super().__init__(parent)
        self.key = key
        self.setMinimumHeight(28)
        column = QVBoxLayout(self)
        column.setContentsMargins(theme.SPACE["xs"], theme.SPACE["xxs"],
                                  theme.SPACE["xs"], theme.SPACE["xxs"])
        column.setSpacing(0)
        column.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.check: style.CheckBox | None = None
        self.badge = QLabel("")
        self.badge.setObjectName("hint")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.hide()
        column.addWidget(self.badge)
        self.reason = QLabel("")
        self.reason.setObjectName("hint")
        self.reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reason.setWordWrap(True)
        self.reason.hide()
        column.addWidget(self.reason)
        self._title = title
        self._fmt = fmt


class DeliverySelector(QWidget):
    """Choose delivery outputs with a content × format matrix."""

    changed = Signal()

    def __init__(self, summary_row: DeliverySummaryRow, parent=None, *,
                 show_summary: bool = True) -> None:
        super().__init__(parent)
        self._show_summary = bool(show_summary)
        self.summary_row = summary_row
        self.summary_row.chevron.hide()
        self.buttons: dict[str, style.CheckBox] = {}
        self.cells: dict[tuple[str, str], _Cell] = {}
        self.format_headers: dict[str, QLabel] = {}
        self.groups: dict[str, QWidget] = {}
        self._items: dict[str, dict] = {}
        self._research_keys: set[str] = set()
        self._config: dict = {key: False for key in _ALL_KEYS}
        self._choices_loaded = False
        self._unavailable: dict[str, str] = {}
        self._locked: dict[str, str] = {}
        self._is_pdf = False
        self._is_docx = False
        self._is_markdown = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE["sm"])

        # ---- 矩阵：内容 × 格式 -------------------------------------------
        matrix = QWidget(self)
        grid = QGridLayout(matrix)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(theme.SPACE["md"])
        grid.setVerticalSpacing(theme.SPACE["xs"])
        corner = QLabel(i18n.tr('内容'))
        corner.setObjectName("sectionLabel")
        corner.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(corner, 0, 0)
        for column, fmt in enumerate(_FORMATS, start=1):
            badge = style.format_badge(fmt, matrix)
            badge.setToolTip(fmt)
            self.format_headers[fmt] = badge
            grid.addWidget(badge, 0, column, Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(_hairline(matrix), 1, 0, 1, len(_FORMATS) + 1)
        for row, (content, title) in enumerate(_CONTENT_ROWS, start=2):
            label = QLabel(i18n.tr(title))
            label.setObjectName("rowTitle")
            label.setWordWrap(True)
            label.setMinimumWidth(150)
            label.setMinimumHeight(28)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(label, row, 0)
            for column, fmt in enumerate(_FORMATS, start=1):
                cell = _Cell(_CELL_KEYS.get((content, fmt), ""), title, fmt, matrix)
                self.cells[(content, fmt)] = cell
                grid.addWidget(cell, row, column)
        grid.setColumnStretch(0, 1)
        grid.setColumnMinimumWidth(0, 168)
        for column in range(1, len(_FORMATS) + 1):
            grid.setColumnStretch(column, 0)
            grid.setColumnMinimumWidth(column, 92)
        layout.addWidget(matrix)
        self.groups["translation_items"] = matrix

        layout.addWidget(_hairline(self))

        # ---- 语言资产：checkbox + 名称 + 格式标签，芯片间留足呼吸感 --------
        assets = QWidget(self)
        assets_layout = QVBoxLayout(assets)
        assets_layout.setContentsMargins(0, 0, 0, 0)
        assets_layout.setSpacing(theme.SPACE["xs"])
        assets_layout.addWidget(style.SectionLabel(i18n.tr('语言资产')))
        chip_host = QWidget(assets)
        chip_row = components.FlowRow(chip_host, spacing=theme.SPACE["md"], fill=False)
        chip_row.setContentsMargins(0, 0, 0, 0)
        self._asset_chips: dict[str, QWidget] = {}
        for key, title, fmt in _ASSETS:
            chip = QWidget(assets)
            chip_layout = QHBoxLayout(chip)
            chip_layout.setContentsMargins(0, 0, 0, 0)
            chip_layout.setSpacing(theme.SPACE["xs"])
            check = style.CheckBox(i18n.tr(title), chip)
            check.setCursor(Qt.CursorShape.PointingHandCursor)
            check.toggled.connect(lambda checked, k=key: self._toggle(k, checked))
            chip_layout.addWidget(check)
            chip_layout.addWidget(style.format_badge(fmt, chip))
            self.buttons[key] = check
            self._asset_chips[key] = chip
            chip_row.addWidget(chip)
        assets_layout.addWidget(chip_host)
        layout.addWidget(assets)
        self.groups["asset_items"] = assets

        # ---- 研究产物（只在研究级策略下出现，保持原有能力） -----------------
        research = QWidget(self)
        research_layout = QVBoxLayout(research)
        research_layout.setContentsMargins(0, 0, 0, 0)
        research_layout.setSpacing(theme.SPACE["xs"])
        research_layout.addWidget(style.SectionLabel(i18n.tr('研究产物')))
        research_host = QWidget(research)
        self._research_row = components.FlowRow(research_host, spacing=theme.SPACE["sm"],
                                                fill=False)
        self._research_row.setContentsMargins(0, 0, 0, 0)
        research_layout.addWidget(research_host)
        research.hide()
        layout.addWidget(research)
        self.groups["research_items"] = research
        self._research_holder = research

        # ---- 摘要（交付页补生成弹窗需要；准备页只保留底部固定栏那条） ----
        if self._show_summary:
            layout.addWidget(self.summary_row)
        else:
            self.summary_row.setVisible(False)
        self.refresh()

    # ---------------------------------------------------------------- choices
    def has_choices(self) -> bool:
        """Whether the output catalogue has been installed on this widget."""
        return self._choices_loaded

    def set_choices(self, choices: dict) -> None:
        self._items = {}
        for group_key in ("translation_items", "asset_items", "research_items"):
            for item in choices.get(group_key) or []:
                self._items[str(item["key"])] = dict(item)
        self._research_keys = {str(item["key"])
                               for item in choices.get("research_items") or []}
        # Matrix cells: create/refresh the checkboxes once we know the catalogue.
        for (content, fmt), key in _CELL_KEYS.items():
            if key in self.buttons:
                continue
            cell = self.cells[(content, fmt)]
            check = style.CheckBox("", cell)
            check.setProperty("iconOnly", True)
            check.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            check.setCursor(Qt.CursorShape.PointingHandCursor)
            row_title = dict(_CONTENT_ROWS)[content]
            check.setAccessibleName(
                i18n.tr('{v0}（{v1} · 实验）', v0=i18n.tr(row_title), v1=fmt)
                if key in _EXPERIMENTAL_KEYS
                else i18n.tr('{v0}（{v1}）', v0=i18n.tr(row_title), v1=fmt))
            check.toggled.connect(lambda checked, k=key: self._toggle(k, checked))
            cell.layout().insertWidget(0, check, 0, Qt.AlignmentFlag.AlignCenter)
            cell.check = check
            self.buttons[key] = check
        # Research products are plain chips: they keep their old names.
        while self._research_row.count():
            item = self._research_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for item in choices.get("research_items") or []:
            key = str(item["key"])
            check = style.CheckBox(i18n.tr(str(item["title"])), self._research_holder)
            check.toggled.connect(lambda checked, k=key: self._toggle(k, checked))
            self.buttons[key] = check
            self._research_row.addWidget(check)
        self._choices_loaded = True
        self.refresh()

    # ------------------------------------------------------------------- state
    def load(self, config: Mapping[str, Any], *, unavailable: dict[str, str],
             locked: dict[str, str] | None = None,
             source: dict | None = None) -> None:
        """Load a saved config; ``source`` says which source formats exist."""
        self._unavailable = dict(unavailable or {})
        self._locked = dict(locked or {})
        if source:
            self._is_pdf = bool(source.get("is_pdf"))
            self._is_docx = bool(source.get("is_docx"))
            self._is_markdown = bool(source.get("is_markdown"))
        else:  # old callers only pass the "why not" map — derive the source type
            self._is_pdf = "deliver_original_pdf" not in self._unavailable
            self._is_docx = "deliver_original_docx" not in self._unavailable
            self._is_markdown = "deliver_markdown" not in self._unavailable
        self._config = self._normalize(dict(config or {}))
        self.refresh()

    def _normalize(self, values: Mapping[str, Any]) -> dict:
        # Every known key (matrix + assets + research) round-trips: dropping a
        # research key here would silently clear `enable_report` on save.
        config = {key: bool((values or {}).get(key))
                  for key in set(self.buttons) | set(_ALL_KEYS)}
        for key, value in (values or {}).items():
            if key in config:
                config[key] = bool(value)
        for (content, fmt), key in _CELL_KEYS.items():
            if not key:
                continue
            if _structural_reason(content, fmt, is_pdf=self._is_pdf,
                                  is_docx=self._is_docx,
                                  is_markdown=self._is_markdown):
                config[key] = False
        for key in self._unavailable:
            if key in config:
                config[key] = False
        for key in self._locked:
            if key in config:
                config[key] = True
        if not config.get("deliver_bilingual_docx"):
            config["enable_annotate"] = False
        return config

    def config(self) -> dict:
        return dict(self._config)

    def _toggle(self, key: str, checked: bool) -> None:
        check = self.buttons.get(key)
        if check is None or not check.isEnabled():
            self.refresh()
            return
        self._config = self._normalize(dict(self._config, **{key: checked}))
        self.refresh()
        self.changed.emit()

    def set_research_visible(self, visible: bool) -> None:
        self._research_holder.setVisible(visible)
        if not visible:
            for key in self._research_keys:
                if key in self._config:
                    self._config[key] = False

    # ------------------------------------------------------------------ render
    def refresh(self) -> None:
        reasons = dict(self._unavailable, **self._locked)
        if not self._config.get("deliver_bilingual_docx") \
                and "enable_annotate" not in reasons:
            reasons["enable_annotate"] = i18n.tr('先选择双语对照 DOCX。')
        for (content, fmt), cell in self.cells.items():
            key = cell.key
            check = cell.check
            structural = _structural_reason(content, fmt, is_pdf=self._is_pdf,
                                            is_docx=self._is_docx,
                                            is_markdown=self._is_markdown)
            if check is None:
                # No backend capability at all: a compact "unavailable" mark; the
                # full reason is the hover text (and the accessibility description).
                cell.badge.hide()
                cell.reason.setText(i18n.tr('不可用'))
                cell.reason.setVisible(bool(structural))
                if structural:
                    accessible = f"{i18n.tr(cell._title)}（{fmt}）· {structural}"
                    cell.reason.setAccessibleName(accessible)
                    cell.reason.setAccessibleDescription(accessible)
                    cell.reason.setToolTip(structural)
                # A one-line label must still get its full line height in the grid;
                # without this the row can be 3–4 px short of the text (long locales).
                line = cell.reason.fontMetrics().lineSpacing() + 2
                cell.reason.setMinimumHeight(line if structural else 0)
                continue
            reason = structural or reasons.get(key, "")
            experimental = key in _EXPERIMENTAL_KEYS
            accessible = (
                i18n.tr('{v0}（{v1} · 实验）', v0=i18n.tr(cell._title), v1=fmt)
                if experimental
                else i18n.tr('{v0}（{v1}）', v0=i18n.tr(cell._title), v1=fmt))
            if structural:
                # #759/CX-93: a cell this *source* cannot produce is not a grey
                # checkbox — no checkbox, "不可用", full reason on hover.
                with QSignalBlocker(check):
                    check.setChecked(False)
                # Disabled as well as hidden: a programmatic setChecked must not
                # sneak an unsupported product into the payload.
                check.setEnabled(False)
                check.setVisible(False)
                cell.badge.hide()
                cell.reason.setText(i18n.tr('不可用'))
                cell.reason.setVisible(True)
                cell.reason.setAccessibleName(f"{accessible} · {structural}")
                cell.reason.setAccessibleDescription(f"{accessible} · {structural}")
                cell.reason.setToolTip(structural)
                line = cell.reason.fontMetrics().lineSpacing() + 2
                cell.reason.setMinimumHeight(line)
                continue
            with QSignalBlocker(check):
                check.setChecked(bool(self._config.get(key)))
            check.setVisible(bool(key))
            if not key:
                check.hide()
            check.setAccessibleName(accessible)
            if reason:
                check.setEnabled(False)
                check.setToolTip(reason)
                check.setAccessibleDescription(f"{accessible} · {reason}")
            else:
                check.setEnabled(True)
                item = self._items.get(key, {})
                check.setToolTip(i18n.tr(str(item.get("detail") or "")))
                check.setAccessibleDescription(accessible)
            if experimental and key:
                cell.badge.setText(i18n.tr('实验'))
                cell.badge.setToolTip(check.toolTip())
                cell.badge.setAccessibleName(accessible)
                cell.badge.setVisible(True)
            else:
                cell.badge.setText("")
                cell.badge.hide()
            # Disabled cells say why on hover only; the grid stays flat and calm.
            cell.reason.setText("")
            cell.reason.hide()
        for key, check in self.buttons.items():
            if key in _CELL_KEYS.values():
                continue
            reason = reasons.get(key, "")
            if key in self._research_keys and self._research_holder.isHidden():
                check.setVisible(False)
                continue
            check.setVisible(True)
            with QSignalBlocker(check):
                check.setChecked(bool(self._config.get(key)))
            check.setEnabled(not reason)
            if reason:
                check.setToolTip(reason)
                check.setAccessibleDescription(reason)
            else:
                item = self._items.get(key, {})
                check.setToolTip(i18n.tr(str(item.get("detail") or "")))
        self.summary_row.set_detail(self.file_summary())

    # ----------------------------------------------------------------- summary
    def file_summary(self, *, formats: bool = True) -> str:
        counts: dict[str, int] = {}
        hidden = self._research_holder.isHidden()
        for key, item in self._items.items():
            if not self._config.get(key) or (hidden and key in self._research_keys):
                continue
            for kind, amount in item.get("file_units") or []:
                counts[kind] = counts.get(kind, 0) + amount
        if not counts:
            return i18n.tr('至少选择一个交付文件')
        summary = i18n.tr('将生成 {count} 个文件', count=sum(counts.values()))
        if formats:
            summary += " · " + " · ".join(f"{kind} ×{count}" for kind, count in counts.items())
        return summary

    def usable_keys(self) -> set[str]:
        """Keys the current source can actually offer (memory writes only these)."""
        usable = set(self.buttons)
        for (content, fmt), key in _CELL_KEYS.items():
            if _structural_reason(content, fmt, is_pdf=self._is_pdf,
                                  is_docx=self._is_docx,
                                  is_markdown=self._is_markdown):
                usable.discard(key)
        for key in self._unavailable:
            usable.discard(key)
        for key in self._locked:
            usable.discard(key)
        return usable

    def has_selection(self) -> bool:
        hidden = self._research_holder.isHidden()
        return any(bool(value) and not (hidden and key in self._research_keys)
                   for key, value in self._config.items())

    def selected_keys(self) -> list[str]:
        return sorted(key for key, value in self._config.items() if value)


# ---------------------------------------------------------------------------
# Remembering the last selection (#759): a *client preference*, never task data.
# ---------------------------------------------------------------------------
def remembered_selection() -> list[str] | None:
    return preferences.delivery_selection()


def apply_remembered_selection(config: Mapping[str, Any]) -> dict:
    """The saved selection applied over a config, or the config when none is saved."""
    keys = remembered_selection()
    result = {str(key): bool(value) for key, value in (config or {}).items()}
    if keys is None:
        return result
    for key in list(result):
        result[key] = False
    for key in keys:
        if key in result:
            result[key] = True
    return result


def remember_selection(config: Mapping[str, Any], *,
                       usable_keys: set[str] | None = None) -> None:
    """Remember the outputs picked now, for the next new task.

    ``usable_keys`` (the selector's current source support) keeps the promise of
    #759: a cell that is unavailable *for this source* is not checked now, but
    the preference recorded earlier for it is kept, so the next task that can
    use it brings it back (CX-93 blocker 1).
    """
    keys = {str(key) for key, value in (config or {}).items() if value}
    if usable_keys is not None:
        previous = set(remembered_selection() or ())
        keys |= {key for key in previous if key not in usable_keys}
    preferences.set_delivery_selection(sorted(keys))
