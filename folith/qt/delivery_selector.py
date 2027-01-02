"""Delivery outputs: a card per main deliverable, one line of chips for the rest (#759).

* one card per **main content** (translation / bilingual / source format), and
  on it one chip per **format** the backend can produce;
* the source-format card is only there for a Word or PDF source, with that format;
  any other format that cannot be made now stays visible as a disabled chip that says
  why (tooltip and accessible description); a format the backend never produces has no
  chip, and its reason sits on the card title;
* notes and language assets share one line: small extras, not deliverables;
* exactly one summary line (at the bottom, next to the start action).

It also remembers the user's last selection in the client preferences so a new
task starts from it (an old task keeps its own saved ``delivery_config``).
"""
from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from . import components, i18n, preferences, style as style_module, theme as theme_module
from .delivery_cards import FileCard, OutputPreview
from .delivery_summary import DeliverySummaryRow
from .format_chips import FormatChip
from .pair_grid import PairGrid, TitleChips

#: (row key, translated title)
_CONTENT_ROWS = (
    ("plain", "译文"),
    ("bilingual", "双语对照"),
    ("annotate", "标记术语与翻译难点"),
    ("original", "保留原格式"),
)
#: 做成卡片的主要成品（键名与 _CONTENT_ROWS 完全一致）；其余的是一行小块。
_PRIMARY_ROWS = ("plain", "bilingual", "original")
_ROW_PATTERNS: dict[str, str] = {
    "plain": "translation",
    "bilingual": "bilingual",
    "original": "translation",
}
_CARD_HINTS: dict[str, str] = {
    "plain": "完整文档",
    "bilingual": "原文译文并列",
}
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
}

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


_MARKDOWN_ONLY_REASON = '仅 Markdown 任务可用。'


def source_reasons(*, is_pdf: bool, is_docx: bool,
                   is_markdown: bool | None = None) -> dict[str, str]:
    """Why a source-type-specific product is unavailable (kept for old callers)."""
    reasons: dict[str, str] = {}
    if not is_pdf:
        reasons["deliver_original_pdf"] = i18n.tr('仅 PDF 原文支持原版式 PDF。')
    if not is_docx:
        reasons["deliver_original_docx"] = i18n.tr('仅 DOCX 任务可用：需要原 DOCX 文件作为写回基础。')
    if is_markdown is False:
        reasons["deliver_markdown"] = i18n.tr(_MARKDOWN_ONLY_REASON)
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
        return i18n.tr(_MARKDOWN_ONLY_REASON)
    return ""


class DeliverySelector(QWidget):
    """Choose delivery outputs: primary deliverables & supporting outputs with live thumbnails."""

    changed = Signal()

    def __init__(self, summary_row: DeliverySummaryRow, parent=None, *,
                 show_summary: bool = True) -> None:
        super().__init__(parent)
        self._show_summary = bool(show_summary)
        self.summary_row = summary_row
        self.summary_row.chevron.hide()
        self.buttons: dict[str, FormatChip] = {}
        self.rows: dict[str, FileCard | TitleChips] = {}
        self.previews: dict[str, OutputPreview] = {}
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
        layout.setSpacing(theme_module.SPACE["md"])

        titles = dict(_CONTENT_ROWS)
        self.primary_group = QWidget()
        layout.addWidget(self.primary_group)
        primary = QVBoxLayout(self.primary_group)
        primary.setContentsMargins(0, 0, 0, 0)
        primary.setSpacing(theme_module.SPACE["sm"] + 1)
        heading = components.RowLabel(i18n.tr('主要成品'))
        style_module.set_text_role(heading, "section")
        primary.addWidget(heading)
        cards = PairGrid(gap=theme_module.SPACE["sm"] + 2, row_gap=theme_module.SPACE["sm"] + 2)
        primary.addWidget(cards)
        for content in _PRIMARY_ROWS:
            formats = [fmt for fmt in _FORMATS if (content, fmt) in _CELL_KEYS]
            wide = content == "original"
            card = FileCard(i18n.tr(titles[content]),
                            i18n.tr(_CARD_HINTS[content]) if content in _CARD_HINTS else "",
                            _ROW_PATTERNS[content], formats[0], wide=wide)
            for fmt in formats:
                key = _CELL_KEYS[(content, fmt)]
                card.add(self._chip(key, fmt, fmt))
            # Formats the backend never produces have no chip; the card says why.
            missing = "\n".join(f"{fmt}：{i18n.tr(_CELL_REASONS[(content, fmt)])}"
                                for fmt in _FORMATS if (content, fmt) in _CELL_REASONS)
            card.title_label.setToolTip(missing)
            card.title_label.setAccessibleDescription(missing)
            self.previews[content] = card.preview
            self.rows[content] = cards.add(card, full=wide)

        extras = self._chip_line(i18n.tr('辅助产物'))
        self.supporting_group = self.rows["annotate"] = self.rows["assets"] = extras
        layout.addWidget(extras)
        for key, title, fmt in _ASSETS:
            # The glossary is what people look for by name; the others by format.
            chip = extras.add(self._chip(key, i18n.tr(title) if fmt == "XLSX" else fmt, fmt))
            chip.setAccessibleName(i18n.tr('{v0}（{v1}）', v0=i18n.tr(title), v1=fmt))
            if fmt == "XLSX":
                extras.add(self._chip("enable_annotate", i18n.tr('难点批注'), "DOCX"))

        # Research products appear only with the research presets.
        self._research_row = self._research_holder = self.rows["research"] = \
            self._chip_line(i18n.tr('研究产物'))
        layout.addWidget(self._research_row)
        self._research_holder.hide()

        # The supplement dialog keeps its summary here; the setup page has it in the footer.
        if self._show_summary:
            layout.addWidget(self.summary_row)
        else:
            self.summary_row.setVisible(False)
        self.refresh()

    @staticmethod
    def _chip_line(title: str) -> TitleChips:
        label = components.RowLabel(title)
        style_module.set_text_role(label, "section")
        return TitleChips(label)

    def _chip(self, key: str, label: str, fmt: str) -> FormatChip:
        chip = FormatChip(label, fmt)
        chip.toggled.connect(lambda checked, k=key: self._toggle(k, checked))
        self.buttons[key] = chip
        return chip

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
        self._research_row.clear()
        for item in choices.get("research_items") or []:
            key = str(item["key"])
            kinds = [kind for kind, _amount in item.get("file_units") or []]
            self._research_row.add(self._chip(key, i18n.tr(str(item["title"])),
                                              kinds[0] if kinds else ""))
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
                                  is_docx=self._is_docx, is_markdown=self._is_markdown):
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
        titles = dict(_CONTENT_ROWS)
        cells = {key: cell for cell, key in _CELL_KEYS.items()}
        for key, chip in self.buttons.items():
            reason = reasons.get(key, "")
            if key in cells:
                content, fmt = cells[key]
                reason = _structural_reason(content, fmt, is_pdf=self._is_pdf,
                                            is_docx=self._is_docx,
                                            is_markdown=self._is_markdown) or reason
                chip.setAccessibleName(i18n.tr('{v0}（{v1}）', v0=i18n.tr(titles[content]), v1=fmt))
            with QSignalBlocker(chip):
                chip.setChecked(bool(self._config.get(key)))
            chip.setEnabled(not reason)
            detail = reason or i18n.tr(str(self._items.get(key, {}).get("detail") or ""))
            name = chip.accessibleName() or chip.text()
            chip.setToolTip("\n".join(part for part in (name, detail) if part))
            chip.setAccessibleDescription(detail)
        self._sync_previews()
        self.summary_row.set_detail(self.file_summary())

    def _sync_previews(self) -> None:
        """Keep each card's thumbnail on the format that will be made."""
        for content in _PRIMARY_ROWS:
            cells = [(fmt, _CELL_KEYS[(content, fmt)]) for fmt in _FORMATS
                     if (content, fmt) in _CELL_KEYS]
            checked = next((fmt for fmt, key in cells if self._config.get(key)), "")
            enabled = next((fmt for fmt, key in cells if self.buttons[key].isEnabled()), "")
            self.previews[content].set_visual(
                _ROW_PATTERNS[content], checked or enabled or cells[0][0],
                active=bool(checked), available=bool(enabled))
        # A source has at most one original format; the other one is not a choice.
        self.buttons["deliver_original_docx"].setVisible(self._is_docx)
        self.buttons["deliver_original_pdf"].setVisible(self._is_pdf)
        self.buttons["deliver_markdown"].setVisible(self._is_markdown)
        self.rows["original"].setVisible(self._is_docx or self._is_pdf or self._is_markdown)

    # ----------------------------------------------------------------- summary
    def file_count(self) -> int:
        total = 0
        hidden = self._research_holder.isHidden()
        for key, item in self._items.items():
            if not self._config.get(key) or (hidden and key in self._research_keys):
                continue
            for _kind, amount in item.get("file_units") or []:
                total += amount
        return total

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
                                  is_docx=self._is_docx, is_markdown=self._is_markdown):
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
