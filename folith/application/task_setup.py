"""One frontend-neutral source of truth for the *pre-translation setup surface*.

The Streamlit shell grew the "新建翻译任务" wizard first, and its presets and
delivery catalog used to live as private constants inside ``app.py``.  The Qt
client now offers the same preparation step, so those tables have to exist once:
two copies would drift, and a user would be able to pick a product in one
surface that the other never produces.

Nothing here is Streamlit- or Qt-specific; this module imports without either
framework (``core`` is imported lazily, exactly like ``commands`` does).

Contents:

* :data:`STRATEGY_PRESETS` — the 快速 / 标准 / 学术增强 workflow presets;
* :data:`BATCH_PROFILES` — batch sizing (fewer calls vs. truncation risk);
* :data:`DELIVERY_PRESETS` — 精简 / 标准 / 完整 / 自定义 output bundles;
* :data:`DELIVERY_TRANSLATION_ITEMS` / :data:`DELIVERY_ASSET_ITEMS` /
  :data:`DELIVERY_RESEARCH_ITEMS` — the per-file products, grouped as the
  delivery step presents them.
"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any, Dict, Iterable, Mapping, Tuple

from folith.application import batch_size as _batch_size

#: Per-task top-level switch for "approve names and settings before starting".
#: Never write this into ``pipeline_config`` before the task starts; the
#: approval feature reads it from the task state and the producer copies it
#: into the saved runtime config when the pipeline actually begins.
APPROVAL_SWITCH_KEY = "book_bible_approval_enabled"

__all__ = [
    "APPROVAL_SWITCH_KEY",
    "BATCH_PROFILES",
    "BATCH_PROFILE_LABELS",
    "CLIENT_DELIVERY_DEFAULT_KEYS",
    "DELIVERY_ASSET_ITEMS",
    "DELIVERY_OUTPUT_KEYS",
    "DELIVERY_PRESETS",
    "default_new_task_delivery",
    "DELIVERY_PRESET_CONFIGS",
    "DELIVERY_PRESET_KEYS",
    "DELIVERY_RESEARCH_ITEMS",
    "DELIVERY_RESEARCH_KEYS",
    "DELIVERY_TRANSLATION_ITEMS",
    "DELIVERY_WIDGET_KEYS",
    "DEFAULT_USAGE_CAP_FIXED",
    "RESEARCH_STRATEGY_PRESETS",
    "STRATEGY_PRESET_LABELS",
    "STRATEGY_PRESET_KEYS",
    "STRATEGY_PRESET_SUMMARIES",
    "STRATEGY_PRESETS",
    "PANEL_STATE_KEYS",
    "USAGE_CAP_DEFAULT_KEY",
    "USAGE_CAP_DEFAULT_MODES",
    "apply_new_task_usage_cap_default",
    "apply_approval_switch",
    "approval_switch_enabled",
    "batch_params",
    "default_delivery_config",
    "delivery_config_for_outputs",
    "delivery_items_for_source",
    "is_markdown_source",
    "delivery_preset_for",
    "expected_delivery_asset_names",
    "calls_cap_for_multiplier",
    "normalize_usage_caps",
    "research_outputs_visible",
    "resolve_usage_cap_default",
    "strategy_preset_for",
    "usage_cap_default_rule_from_state",
    "usage_caps_from_state",
]

# ---------------------------------------------------------------------------
# translation strategy presets
# ---------------------------------------------------------------------------

#: Workflow presets.  A preset is a *template*: the effective configuration is
#: the preset's values, optionally adjusted in the advanced section.
STRATEGY_PRESETS: Dict[str, Dict[str, Any]] = {
    # 快速 is genuinely faster (acceptance feedback 13.5 B): bigger batches,
    # higher concurrency and no per-batch knowledge feedback.  Before this it
    # differed from 标准 by +6 % calls only, which no user could feel.
    "快速": {
        "auto_term": False, "use_tm": True,
        "enable_understanding": False,
        "enable_review": False, "strict_terminology_governance": False,
        "segmentation_mode": "sentence", "translation_concurrency": 6,
        "batch_profile": "均衡", "knowledge_feedback": False,
    },
    "标准": {
        "auto_term": True, "use_tm": True,
        "enable_understanding": True,
        "enable_review": False, "strict_terminology_governance": False,
        "segmentation_mode": "sentence", "translation_concurrency": 4,
        "batch_profile": "保守", "knowledge_feedback": True,
    },
    "学术增强": {
        "auto_term": True, "use_tm": True,
        "enable_understanding": True,
        "enable_review": True, "strict_terminology_governance": True,
        "segmentation_mode": "sentence", "translation_concurrency": 4,
        "batch_profile": "保守", "knowledge_feedback": True,
    },
}
STRATEGY_PRESET_KEYS: Tuple[str, ...] = tuple(STRATEGY_PRESETS)

#: User-facing names.  The internal key stays stable; only the label changes.
STRATEGY_PRESET_LABELS: Dict[str, str] = {
    "快速": "快速",
    "标准": "标准",
    "学术增强": "精细",
}

#: One-line summaries for **compact** surfaces (the desktop preparation panel).
#:
#: They must describe what the preset's :data:`STRATEGY_PRESETS` values actually
#: do — the preset is the template, so a summary that promises more than the
#: configuration delivers is a lie the user only discovers after a full run:
#:
#: * 快速     — no document profile, no term extraction, no review;
#: * 标准     — document profile + term extraction, still no review pass;
#: * 学术增强 — adds the review pass and locks the confirmed terminology.
#:   The pass is **risk-routed** (:data:`review_gate.REVIEW_MODE_RISK_SELECTIVE`
#:   is the runtime default): the deterministic checks run on every batch and the
#:   independent semantic reviewer only sees the batches they flag.  The summary
#:   must say that, not "every segment is reviewed" (#650).
#:
#: The Streamlit wizard renders its own, longer card copy
#: (``app.py:_preset_card_html``, with expectation / workflow / trade-off
#: metrics); this table is the short form for surfaces with one line of room.
STRATEGY_PRESET_SUMMARIES: Dict[str, str] = {
    "快速": "只翻译，适合先看个大概或内部阅读",
    "标准": "加文档画像与术语识别，适合正式翻译",
    "学术增强": "规则检查后，被判为有风险的批次再由模型独立审校，并锁定已确认术语",
}

#: Batch strategy: a bigger batch means fewer calls (faster) but a higher risk
#: of a mismatched or truncated response.  Measured on this repo's 82-segment
#: document: 保守 32 batches, 均衡 17, 快速 13.
BATCH_PROFILES: Dict[str, Dict[str, Any]] = {
    "保守": {"batch_size": 4, "max_batch_chars": 2400,
             "hint": "每批最多 4 段 / 2400 字符；调用次数最多，单次响应最稳"},
    "均衡": {"batch_size": 6, "max_batch_chars": 4800,
             "hint": "每批最多 6 段 / 4800 字符；调用次数约减半"},
    "快速": {"batch_size": 8, "max_batch_chars": 6400,
             "hint": "每批最多 8 段 / 6400 字符；最快，但更容易出现返回项数不符"},
}

#: Display names for the batch profiles.  ``保守 / 均衡 / 快速`` reads as a
#: quality ladder (safe → fast); the underlying ``batch_size`` only changes how
#: many segments share one request, so the labels say what actually differs —
#: request scheduling.  The keys (and therefore every serialized value) stay put.
BATCH_PROFILE_LABELS: Dict[str, str] = {
    "保守": "稳妥",
    "均衡": "均衡",
    "快速": "高吞吐",
}


def batch_params(config: Mapping[str, Any] | None) -> Tuple[int, int]:
    """Map a batch profile to ``(batch_size, max_batch_chars)``.

    The value is a preset name or a custom size (``custom:<chars>``, see
    :mod:`folith.application.batch_size`); anything else reads as 保守.
    """
    profile = str((config or {}).get("batch_profile") or "保守")
    return (_batch_size.params_for(profile, BATCH_PROFILES)
            or _batch_size.params_for("保守", BATCH_PROFILES))


# ---------------------------------------------------------------------------
# delivery products
# ---------------------------------------------------------------------------

def default_delivery_config() -> Dict[str, Any]:
    """The core's neutral delivery defaults (lazy import; no core at import time)."""
    import core  # noqa: PLC0415 - frontend-neutral module must stay import-light

    return core.default_delivery_config()


#: Every delivery key the export pipeline understands.
DELIVERY_OUTPUT_KEYS: Tuple[str, ...] = (
    "enable_annotate", "enable_report", "deliver_plain_docx",
    "deliver_bilingual_docx", "deliver_pdf", "deliver_original_pdf",
    "deliver_original_docx", "deliver_epub", "deliver_bilingual_epub",
    "deliver_markdown", "deliver_original_tabular", "deliver_terms_xlsx",
    "deliver_tbx", "deliver_tmx", "deliver_jsonl", "deliver_evidence",
    "deliver_cases", "deliver_academic_workspace", "deliver_review_report",
)

#: Delivery switches persisted as client-level defaults in the desktop settings.
CLIENT_DELIVERY_DEFAULT_KEYS: Tuple[str, ...] = (
    "deliver_plain_docx", "deliver_bilingual_docx",
    "deliver_pdf", "deliver_original_pdf", "deliver_original_docx",
    "deliver_epub", "deliver_bilingual_epub", "deliver_markdown",
    "deliver_terms_xlsx",
    "deliver_evidence", "deliver_review_report",
)


def is_markdown_source(filename: Any) -> bool:
    """Whether a task's source has Markdown syntax that can be written back."""
    return str(filename or "").lower().endswith((".md", ".markdown"))


def expected_delivery_asset_names(
    configured: Mapping[str, Any],
    *,
    include_original_docx: bool = True,
    include_markdown: bool | None = None,
    source_filename: Any = "",
) -> list[str]:
    """Preview asset filenames promised by a normalized ``delivery_config``."""
    if include_markdown is None:
        include_markdown = is_markdown_source(source_filename)
    names: list[str] = []
    mapping = (
        ("deliver_plain_docx", "translation.docx"),
        ("deliver_bilingual_docx", "bilingual.docx"),
        ("deliver_pdf", "translation.pdf"),
        ("deliver_original_pdf", "original_layout.pdf"),
        ("deliver_original_docx", "original_format.docx"),
        ("deliver_epub", "translation.epub"),
        ("deliver_bilingual_epub", "bilingual.epub"),
        ("deliver_markdown", "translation.md"),
        ("deliver_original_tabular", "translation.tabular"),
        ("deliver_terms_xlsx", "terms.xlsx"),
        ("deliver_evidence", "segment_evidence.jsonl"),
    )
    for key, asset_name in mapping:
        if key == "deliver_original_docx" and not include_original_docx:
            continue
        if key == "deliver_markdown" and not include_markdown:
            continue
        if key == "deliver_original_tabular":
            from folith.tabular.export import tabular_asset_name  # noqa: PLC0415
            from folith.tabular.pipeline import is_tabular_filename  # noqa: PLC0415
            if not is_tabular_filename(source_filename):
                continue
            if configured.get(key):
                names.append(tabular_asset_name(source_filename))
            continue
        if configured.get(key):
            names.append(asset_name)
    return names

#: The research-only products: additional products, never invisible extras
#: hidden behind an ordinary translation bundle.
DELIVERY_RESEARCH_KEYS: Tuple[str, ...] = (
    "enable_report", "deliver_evidence", "deliver_cases",
    "deliver_academic_workspace", "deliver_review_report",
)


def delivery_config_for_outputs(*selected: str) -> Dict[str, Any]:
    """A complete export config with exactly ``selected`` products enabled."""
    config = default_delivery_config()
    for key in DELIVERY_OUTPUT_KEYS:
        config[key] = False
    for key in selected:
        if key in config:
            config[key] = True
    return config


def default_new_task_delivery() -> Dict[str, Any]:
    """The outputs a brand-new task starts from when nothing was remembered (#759).

    Plain-translation DOCX + bilingual DOCX + plain-translation EPUB + terms
    XLSX = four files; this replaces the old "standard" preset as the default.
    """
    return delivery_config_for_outputs(
        "deliver_plain_docx", "deliver_bilingual_docx", "deliver_epub",
        "deliver_terms_xlsx")


DELIVERY_PRESETS: Dict[str, Dict[str, Any]] = {
    "compact": {
        "label": "精简交付",
        "description": "只保留最终译文，适合快速分享或内部查看。",
        "outputs": ("deliver_plain_docx",),
    },
    "standard": {
        "label": "标准交付",
        "description": "适合大多数正式翻译任务。",
        "outputs": ("deliver_plain_docx", "deliver_bilingual_docx",
                    "deliver_terms_xlsx"),
    },
    "complete": {
        "label": "完整交付",
        "description": "同时提供分享、审校与 CAT 工具需要的语言资产。",
        "outputs": ("deliver_plain_docx", "deliver_bilingual_docx", "deliver_pdf",
                    "deliver_original_pdf", "deliver_terms_xlsx", "deliver_tmx",
                    "deliver_tbx"),
    },
    "custom": {
        "label": "自定义",
        "description": "按你的交付对象和下游工具手动配置。",
        "outputs": (),
    },
}
DELIVERY_PRESET_KEYS: Tuple[str, ...] = tuple(DELIVERY_PRESETS)
DELIVERY_PRESET_CONFIGS: Dict[str, Dict[str, Any]] = {
    key: delivery_config_for_outputs(*value["outputs"])
    for key, value in DELIVERY_PRESETS.items()
    if key != "custom"
}

#: Widget keys the delivery step owns (used by the Streamlit shell to reset its
#: widgets when a preset is applied).
DELIVERY_WIDGET_KEYS: Tuple[str, ...] = (
    "deliver_plain_docx", "deliver_bilingual_docx", "deliver_pdf",
    "deliver_original_pdf", "deliver_original_docx", "deliver_epub",
    "deliver_bilingual_epub", "deliver_markdown",
    "output_annotate", "deliver_terms_xlsx", "deliver_tmx", "deliver_tbx",
    "deliver_jsonl", "output_report", "deliver_evidence", "deliver_cases",
    "deliver_academic_workspace", "deliver_review_report",
)

#: Strategy names that unlock the research-product section.  Keeping the mapping
#: here makes the "策略 → 交付内容" dependency explicit and gives future
#: research-grade strategies one place to join.
#:
#: Both spellings of the research-grade preset are listed: the internal key and
#: every label it has ever been displayed under (the label moved from 深度研究 to
#: 精细, and a caller that passes the label instead of the key must still unlock
#: the section).
RESEARCH_STRATEGY_PRESETS = frozenset({
    "学术增强", "研究与报告", "研究级", "深度研究", "精细"})


def research_outputs_visible(preset_label: str | None = None,
                            strategy_config: Mapping[str, Any] | None = None) -> bool:
    """Whether the research-product section applies to this strategy."""
    label = preset_label or "标准"
    config = strategy_config or {}
    return (label in RESEARCH_STRATEGY_PRESETS
            or bool(config.get("research_outputs_enabled")))


DELIVERY_TRANSLATION_ITEMS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "deliver_plain_docx", "title": "纯译文", "format": "DOCX",
        "detail": "仅包含目标语言译文。",
        "file_units": (("DOCX", 1),),
        "disambig_fmt": True,
    },
    {
        "key": "deliver_bilingual_docx", "title": "双语对照", "format": "DOCX",
        "detail": "原文与译文并列，适合审校。",
        "file_units": (("DOCX", 1),),
    },
    {
        "key": "enable_annotate", "title": "标记术语与翻译难点", "format": "",
        "detail": "标出生僻词、专业术语和疑难句。", "nested": True,
        "file_units": (("DOCX", 1),),
    },
    {
        "key": "deliver_pdf", "title": "纯译文", "format": "PDF",
        "detail": "适合分享、打印与最终交付。",
        "file_units": (("PDF", 1),),
        "disambig_fmt": True,
    },
    {
        "key": "deliver_original_pdf", "title": "原排版译文", "format": "PDF",
        "detail": "保留原文件的版式、图形与表格，译文就位；未完成的区域会在页面上标出。",
        "file_units": (("PDF", 1),),
        "disambig_fmt": True,
        # Only a PDF source has page geometry to rebuild from.
        "pdf_only": True,
    },
    {
        "key": "deliver_original_docx", "title": "原格式译文", "format": "DOCX",
        "detail": "在原 DOCX 文件上写回译文，保留样式、表格、脚注与页眉页脚；"
                  "未翻译的内容会在交付报告中列出。",
        "file_units": (("DOCX", 1),),
        "disambig_fmt": True,
        # Only a DOCX source has a package to write back into.
        "docx_only": True,
    },
    {
        "key": "deliver_epub", "title": "译文电子书", "format": "EPUB",
        "detail": "保留原图与段落顺序，支持阅读器调整字号；适用于 EPUB、普通 PDF / DOCX"
                  "（TXT、Markdown 为纯文字重建）。",
        "file_units": (("EPUB", 1),),
    },
    {
        "key": "deliver_markdown", "title": "Markdown（原格式）", "format": "MD",
        "detail": "保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "file_units": (("MD", 1),),
        # Only a Markdown source has syntax that can be written back into.
        "md_only": True,
    },
    {
        "key": "deliver_bilingual_epub", "title": "双语电子书（实验）", "format": "EPUB",
        "detail": "实验功能：每段原文在上、译文在下交替排版，保留图片与章节目录，支持阅读器调整字号；"
                  "默认关闭，尚未经实机阅读器验收。",
        "file_units": (("EPUB", 1),),
        "experimental": True,
    },
)
DELIVERY_ASSET_ITEMS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "deliver_terms_xlsx", "title": "术语表", "format": "XLSX",
        "detail": "便于人工查看、编辑和交付。",
        "file_units": (("XLSX", 1),),
    },
    {
        "key": "deliver_tmx", "title": "翻译记忆", "format": "TMX",
        "detail": "可导入 Trados、memoQ 等 CAT 工具。",
        "file_units": (("TMX", 1),),
    },
    {
        "key": "deliver_tbx", "title": "标准术语库", "format": "TBX",
        "detail": "用于术语管理与跨系统交换。",
        "file_units": (("TBX", 1),),
    },
    {
        "key": "deliver_jsonl", "title": "结构化数据", "format": "JSONL",
        "detail": "用于 AI、自动化与二次处理。",
        "file_units": (("JSONL", 1),),
    },
)
DELIVERY_RESEARCH_ITEMS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "enable_report", "title": "翻译实践报告", "format": "DOCX + MD",
        "detail": "基于项目数据、案例和引用证据生成。",
        "file_units": (("DOCX", 1), ("MD", 1)),
    },
    {
        "key": "deliver_evidence", "title": "翻译过程证据", "format": "JSONL",
        "detail": "保存批次翻译、审校与修订的可追溯证据。",
        "file_units": (("JSONL", 1),),
    },
    {
        "key": "deliver_cases", "title": "案例候选", "format": "JSON",
        "detail": "导出符合资格的真实修订案例。",
        "file_units": (("JSON", 1),),
    },
    {
        "key": "deliver_academic_workspace", "title": "学术写作工作区", "format": "ZIP",
        "detail": "打包论证大纲与写作素材。",
        "file_units": (("ZIP", 1),),
    },
    {
        "key": "deliver_review_report", "title": "审校报告", "format": "MD",
        "detail": "记录审校发现与处理结果。",
        "file_units": (("MD", 1),),
    },
)


def delivery_items_for_source(items: Iterable[Mapping[str, Any]],
                              source_is_pdf: bool,
                              source_is_docx: bool | None = None,
                              source_is_markdown: bool | None = None,
                              ) -> Tuple[Mapping[str, Any], ...]:
    """Drop rows that can never be produced for this source.

    PDF-only rows go for a non-PDF source.  DOCX-only / Markdown-only rows go
    when the caller says the source is not that format (``None`` keeps them).
    """
    return tuple(
        item for item in items
        if (source_is_pdf or not item.get("pdf_only"))
        and (source_is_docx is None or source_is_docx or not item.get("docx_only"))
        and (source_is_markdown is None or source_is_markdown or not item.get("md_only")))


#: Keys the preparation surface writes for its own round-trip.
#:
#: The resolver only reads *some* of these back (the ones with state keys in
#: :mod:`folith.application.settings`); the rest are carried so reopening the
#: panel shows what the user chose instead of a rebuilt guess.  Unknown keys are
#: ignored by the core, so this stays additive.
PANEL_STATE_KEYS: Tuple[str, ...] = (
    "strategy_preset", "batch_profile", "translation_concurrency",
    "knowledge_feedback",
    "enable_review", "review_mode", "strict_terminology_governance",
    "translation_theory",
    "ocr_language", "ocr_mode", "ocr_backend", "ocr_quality",
    # 原文语言（「准备」页选择或由智能画像识别）：读扫描页时交给视觉模型。
    "source_lang",
    # 本任务的调用次数 / token 上限（规范化为 {"max_calls", "max_tokens"} 或空）。
    "usage_caps",
)


#: Top-level task key carrying the per-task usage caps (see ``usage_caps.py``).
USAGE_CAP_DEFAULT_KEY = "usage_cap_default"
USAGE_CAP_DEFAULT_MODES: Tuple[str, ...] = ("off", "1.5", "2", "fixed")
DEFAULT_USAGE_CAP_FIXED = 50


def _cap_value(value: Any, *, label: str) -> int | None:
    """One cap field: empty/zero means unlimited; negative/garbage is refused."""
    if value is None or isinstance(value, bool):
        if isinstance(value, bool):
            raise ValueError(f"{label} 必须是正整数，留空表示不限。")
        return None
    if isinstance(value, int):
        number = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if not text.lstrip("+").isdigit():
            raise ValueError(f"{label} 必须是正整数，留空表示不限。")
        number = int(text)
    if number < 0:
        raise ValueError(f"{label} 不能为负数。")
    return number or None


def normalize_usage_caps(value: Any) -> Dict[str, Any] | None:
    """Normalize a panels/state cap record; ``None`` means unlimited."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("用量上限格式无效。")
    calls = _cap_value(value.get("max_calls"), label="最多调用次数")
    tokens = _cap_value(value.get("max_tokens"), label="最多 token")
    if calls is None and tokens is None:
        return None
    return {"max_calls": calls, "max_tokens": tokens}


def usage_caps_from_state(state: Mapping[str, Any] | None) -> Dict[str, Any] | None:
    """The saved cap record of a task, or ``None`` when it has none."""
    if not isinstance(state, Mapping):
        return None
    raw = state.get("usage_caps")
    if raw is None:
        return None
    try:
        return normalize_usage_caps(raw)
    except ValueError:
        return None


def usage_cap_default_rule_from_state(
        state: Mapping[str, Any] | None) -> Dict[str, Any] | None:
    """The default rule snapshotted when this task was created, if any."""
    if not isinstance(state, Mapping):
        return None
    raw = state.get(USAGE_CAP_DEFAULT_KEY)
    if not isinstance(raw, Mapping):
        return None
    mode = str(raw.get("mode") or "").strip()
    if mode not in ("1.5", "2", "fixed"):
        return None
    rule: Dict[str, Any] = {"mode": mode}
    if mode == "fixed":
        rule["fixed"] = raw.get("fixed")
    return rule


def calls_cap_for_multiplier(estimate_calls: Any, multiplier: float) -> int | None:
    """``max(ceil(estimate × multiplier), estimate + 12)``, or ``None`` without one."""
    try:
        estimate = int(estimate_calls or 0)
    except (TypeError, ValueError):
        estimate = 0
    if estimate <= 0:
        return None
    scaled = math.ceil(Fraction(estimate) * Fraction(str(multiplier)))
    return max(scaled, estimate + 12)


def resolve_usage_cap_default(rule: Mapping[str, Any] | None,
                              estimate_calls: Any) -> Dict[str, Any]:
    """Resolve a task's snapshotted default rule to concrete caps.

    Factor modes depend on the estimate: without one the task stays uncapped
    and ``reason`` says why (never a silent zero).
    """
    result: Dict[str, Any] = {"max_calls": None, "max_tokens": None, "reason": ""}
    if not isinstance(rule, Mapping):
        return result
    mode = str(rule.get("mode") or "off").strip()
    if mode in ("1.5", "2"):
        calls = calls_cap_for_multiplier(estimate_calls, float(mode))
        if calls is None:
            result["reason"] = "no_estimate"
        else:
            result["max_calls"] = calls
        return result
    if mode == "fixed":
        try:
            fixed = _cap_value(rule.get("fixed"), label="固定次数")
        except ValueError:
            fixed = None
        if fixed is None:
            result["reason"] = "invalid_fixed"
        else:
            result["max_calls"] = int(fixed)
        return result
    return result


def apply_new_task_usage_cap_default(state: dict, explicit: Mapping[str, Any]) -> None:
    """Snapshot the default cap choice onto a newly created task.

    ``off`` leaves the task shape exactly as before.  A fixed count can be
    recorded immediately; a multiplier is recorded as a rule and resolved once
    the document estimate is available.
    """
    mode = str(explicit.get("usage_cap_default_mode") or "off").strip()
    if mode not in USAGE_CAP_DEFAULT_MODES or mode == "off":
        state.pop(USAGE_CAP_DEFAULT_KEY, None)
        return
    if mode == "fixed":
        raw_fixed = explicit.get("usage_cap_default_fixed", DEFAULT_USAGE_CAP_FIXED)
        try:
            fixed = _cap_value(raw_fixed, label="固定次数")
        except ValueError:
            fixed = None
        if fixed is not None:
            state["usage_caps"] = {"max_calls": int(fixed), "max_tokens": None}
            state.pop(USAGE_CAP_DEFAULT_KEY, None)
        else:
            state[USAGE_CAP_DEFAULT_KEY] = {"mode": "fixed",
                                            "fixed": raw_fixed}
        return
    state[USAGE_CAP_DEFAULT_KEY] = {"mode": mode}


def approval_switch_enabled(state: Mapping[str, Any] | None) -> bool:
    """Whether this task asked to approve names and settings before starting."""
    if not isinstance(state, Mapping):
        return False
    value = state.get(APPROVAL_SWITCH_KEY, False)
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def apply_approval_switch(state: dict, enabled: Any) -> None:
    """Store the task-level switch only when on; off stays absent like today."""
    if isinstance(enabled, str):
        on = enabled.strip().casefold() in {"1", "true", "yes", "on"}
    else:
        on = bool(enabled)
    if on:
        state[APPROVAL_SWITCH_KEY] = True
    else:
        state.pop(APPROVAL_SWITCH_KEY, None)


def strategy_preset_for(strategy: Mapping[str, Any]) -> str:
    """The preset whose template matches ``strategy`` exactly, else ``"标准"``.

    Used to highlight the chosen card on reopen; an adjusted strategy simply
    shows no card highlighted rather than silently claiming to be a preset.
    """
    for label, config in STRATEGY_PRESETS.items():
        if all(strategy.get(key) == value for key, value in config.items()):
            return label
    return ""


def delivery_preset_for(delivery: Mapping[str, Any]) -> str:
    """The delivery preset whose product set matches ``delivery``, else ``"custom"``."""
    for key, meta in DELIVERY_PRESETS.items():
        if key == "custom":
            continue
        expected = DELIVERY_PRESET_CONFIGS[key]
        if all(bool(delivery.get(name)) == bool(value) for name, value in expected.items()):
            return key
    return "custom"
