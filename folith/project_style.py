"""Project-level style guide: structured asset, Markdown/DOCX import, checks (#477).

This is the first slice of the project style guide.  It turns the previously
free-form ``style_rules`` text into a structured project asset with six named
sections (register, person, punctuation, numbers & units, citation, banned
words) plus a ``free_notes`` bucket.  It deliberately has no UI, no model call
and no task-state write: the project page and the pipeline both consume this
module.

The guide is bounded when it enters a prompt (:func:`prompt_block`) and its
deterministic checks return ordinary review findings with an explicit
``rule_source``.  Unrecognised Markdown/DOCX sections are never dropped: they
are kept verbatim in ``free_notes`` and reported as import warnings.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence, Tuple

STYLE_GUIDE_SCHEMA = "folith-project-style-v1"
STYLE_GUIDE_FIELDS: Tuple[str, ...] = (
    "register", "person", "punctuation", "numbers_units", "citation",
)
STYLE_GUIDE_LABELS: Dict[str, str] = {
    "register": "语域",
    "person": "人称",
    "punctuation": "标点",
    "numbers_units": "数字与单位",
    "citation": "引文格式",
    "banned_words": "禁用词",
    "free_notes": "自由说明",
}
FIELD_ALIASES: Dict[str, str] = {
    "register": "register", "语域": "register", "文体": "register", "tone": "register",
    "person": "person", "人称": "person", "视角": "person",
    "point of view": "person", "pov": "person",
    "punctuation": "punctuation", "标点": "punctuation", "标点符号": "punctuation",
    "numbers_units": "numbers_units", "numbers and units": "numbers_units",
    "number and unit": "numbers_units", "数字与单位": "numbers_units",
    "数字": "numbers_units", "单位": "numbers_units",
    "citation": "citation", "引文格式": "citation", "引文": "citation",
    "引用格式": "citation", "citation format": "citation",
    "banned_words": "banned_words", "banned words": "banned_words",
    "禁用词": "banned_words", "禁用词语": "banned_words",
    "free_notes": "free_notes", "自由说明": "free_notes", "其他": "free_notes",
    "其他说明": "free_notes", "notes": "free_notes",
}
MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_PROMPT_CHARS = 1200
MAX_CHECK_FINDINGS = 20

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_LIST_PREFIX_RE = re.compile(r"^(?:[-*•·]|\d+[.)])\s*")
_THOUSANDS_MARKERS = ("千分位", "thousands", "thousand separator", "comma separator",
                      "逗号分隔", "三位一逗")
_FULLWIDTH_MARKERS = ("全角", "fullwidth", "full-width", "full width")
_HALFWIDTH_MARKERS = ("半角", "halfwidth", "half-width", "half width")
_THOUSANDS_RE = re.compile(r"(?<![\d,])(\d{5,})(?![\d,])")
_ASCII_DIGIT_RUN_RE = re.compile(r"(?<!\d)[0-9]+(?!\d)")
_FULLWIDTH_DIGIT_RUN_RE = re.compile(r"[０-９]+")


def empty_style_guide() -> Dict[str, Any]:
    return {
        "schema_version": STYLE_GUIDE_SCHEMA,
        "register": "",
        "person": "",
        "punctuation": "",
        "numbers_units": "",
        "citation": "",
        "banned_words": [],
        "free_notes": "",
    }


def _as_text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list, tuple)):
        return ""
    return str(value).strip()


def _as_words(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[\n,，;；]+", value)
    elif isinstance(value, (list, tuple, set)):
        parts = []
        for item in value:
            parts.extend(re.split(r"[\n,，;；]+", str(item or "")))
    else:
        return []
    words: List[str] = []
    seen = set()
    for part in parts:
        word = _LIST_PREFIX_RE.sub("", str(part or "").strip()).strip()
        if not word:
            continue
        key = word.casefold()
        if key in seen:
            continue
        seen.add(key)
        words.append(word)
    return words


def normalize_style_guide(value: Any) -> Dict[str, Any]:
    """Return the canonical guide shape, accepting Chinese/English aliases."""
    result = empty_style_guide()
    raw = value if isinstance(value, Mapping) else {}
    for key, item in raw.items():
        canonical = FIELD_ALIASES.get(str(key or "").strip().casefold()) \
            or FIELD_ALIASES.get(str(key or "").strip())
        if canonical and canonical in result:
            if canonical == "banned_words":
                result[canonical] = _as_words(item)
            else:
                result[canonical] = _as_text(item)
    if "banned_words" not in raw and "禁用词" in raw:
        result["banned_words"] = _as_words(raw.get("禁用词"))
    return result


@dataclass(frozen=True)
class StyleGuideImport:
    """One import result: canonical guide plus stable warning codes."""

    guide: Dict[str, Any]
    warnings: Tuple[str, ...] = ()
    source_kind: str = "markdown"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "guide": dict(self.guide),
            "warnings": list(self.warnings),
            "source_kind": self.source_kind,
        }


def _append_free_notes(existing: str, block: str) -> str:
    block = str(block or "").strip()
    if not block:
        return existing
    return f"{existing}\n\n{block}".strip() if existing else block


def _field_for_heading(title: str) -> str:
    key = str(title or "").strip().casefold()
    return FIELD_ALIASES.get(key, "")


def import_markdown(text: str, *, source_kind: str = "markdown") -> StyleGuideImport:
    """Parse a Markdown style guide with conventional section headings."""
    guide = empty_style_guide()
    warnings: List[str] = []
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return StyleGuideImport(guide, ("empty_document",), source_kind)

    current_field = ""
    buffer: List[str] = []
    recognized = False

    def flush() -> None:
        nonlocal recognized
        body = "\n".join(buffer).strip()
        if not body:
            return
        if not current_field:
            guide["free_notes"] = _append_free_notes(guide["free_notes"], body)
            warnings.append("preamble")
            return
        if current_field != "free_notes":
            recognized = True
        if current_field == "banned_words":
            guide["banned_words"] = _as_words(body)
        elif current_field == "free_notes":
            guide["free_notes"] = _append_free_notes(guide["free_notes"], body)
        else:
            guide[current_field] = (guide[current_field] + "\n" + body).strip() \
                if guide[current_field] else body

    for line in raw.split("\n"):
        match = _HEADING_RE.match(line)
        if not match:
            buffer.append(line)
            continue
        flush()
        buffer = []
        title = match.group(2).strip()
        if title.casefold() in {"项目风格指南", "project style guide", "style guide"}:
            current_field = ""
            continue
        current_field = _field_for_heading(title)
        if not current_field:
            warnings.append(f"unrecognized_section:{title}")
            current_field = "free_notes"
            # Keep the heading; the next flush appends the heading and its body.
            buffer = [line]
    flush()

    # A second pass is not needed for recognised sections; unparsed free blocks
    # were already captured by the ``free_notes`` field.  Keep a stable note
    # when no named section was recognised at all.
    if not recognized and not guide["free_notes"]:
        guide["free_notes"] = raw.strip()
    elif not recognized:
        warnings.append("no_recognized_sections")
    if guide["free_notes"] and not recognized:
        warnings.append("free_notes_only")
    return StyleGuideImport(guide, tuple(dict.fromkeys(warnings)), source_kind)


def _docx_markdown(data: bytes) -> str:
    from docx import Document

    document = Document(io.BytesIO(data))
    lines: List[str] = []
    for paragraph in document.paragraphs:
        text = str(paragraph.text or "").strip()
        if not text:
            continue
        style = str(getattr(getattr(paragraph, "style", None), "name", "") or "")
        style_lower = style.casefold()
        if style_lower.startswith("heading"):
            number = re.search(r"\d+", style)
            level = min(int(number.group(0)) if number else 1, 6)
            lines.append("#" * level + " " + text)
        elif "list bullet" in style_lower or "list paragraph" in style_lower:
            lines.append("- " + text)
        elif "list number" in style_lower:
            lines.append("1. " + text)
        else:
            lines.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [str(cell.text or "").strip() for cell in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def import_docx(data: bytes) -> StyleGuideImport:
    """Convert a DOCX document to Markdown headings and parse it."""
    return import_markdown(_docx_markdown(data), source_kind="docx")


def import_file(path: str, *, kind: str = "") -> StyleGuideImport:
    """Read a Markdown / DOCX style guide from disk, bounded by size."""
    from pathlib import Path

    raw = Path(path).read_bytes()
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError(f"风格指南文件过大（上限 {MAX_IMPORT_BYTES // 1024 // 1024} MB）")
    suffix = str(kind or Path(path).suffix).strip().lower()
    if suffix in {".docx", "docx"}:
        return import_docx(raw)
    if suffix in {".md", ".markdown", "markdown", "md", ".txt", "txt"}:
        return import_markdown(raw.decode("utf-8-sig"))
    raise ValueError("只支持 Markdown（.md/.txt）或 Word（.docx）风格指南")


def export_markdown(value: Any) -> str:
    """Export the structured guide as a stable Markdown document."""
    guide = normalize_style_guide(value)
    lines = ["# 项目风格指南", ""]
    for field in STYLE_GUIDE_FIELDS:
        body = str(guide.get(field) or "").strip()
        if not body:
            continue
        lines.extend([f"## {STYLE_GUIDE_LABELS[field]}", body, ""])
    words = list(guide.get("banned_words") or [])
    if words:
        lines.append(f"## {STYLE_GUIDE_LABELS['banned_words']}")
        lines.extend(f"- {word}" for word in words)
        lines.append("")
    notes = str(guide.get("free_notes") or "").strip()
    if notes:
        lines.extend([f"## {STYLE_GUIDE_LABELS['free_notes']}", notes, ""])
    return "\n".join(lines).rstrip() + "\n"


def _truncate(text: str, limit: int) -> str:
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    return text[:max(0, limit - 1)].rstrip() + "…"


def prompt_block(
    value: Any, *, max_chars: int = MAX_PROMPT_CHARS,
    truncated_marker: str = "",
) -> str:
    """Bounded, deterministic style-guide block for translation/review prompts.

    When the block does not fit, it is cut at a paragraph/field boundary and
    the caller may pass ``truncated_marker`` so the prompt says it was cut.
    """
    guide = normalize_style_guide(value)
    parts: List[str] = []
    # Banned words come first: they are short and must survive the final bound.
    words = list(guide.get("banned_words") or [])[:40]
    if words:
        parts.append(f"禁用词：{'、'.join(words)}")
    for field in STYLE_GUIDE_FIELDS:
        body = str(guide.get(field) or "").strip()
        if body:
            parts.append(f"{STYLE_GUIDE_LABELS[field]}：{body}")
    notes = str(guide.get("free_notes") or "").strip()
    if notes:
        parts.append(f"自由说明：{notes}")
    if not parts:
        return ""
    text = _truncate_fields("【项目风格指南】", parts, int(max_chars),
                            truncated_marker)
    return text


def _truncate_fields(header: str, parts: Sequence[str], limit: int,
                     marker: str) -> str:
    """Keep whole fields/paragraphs up to *limit*; mark a real truncation."""
    limit = max(0, int(limit))
    marker = str(marker or "").strip()
    full = "\n".join([header, *parts])
    if len(full) <= limit:
        return full
    budget = max(0, limit - (len(marker) + 1 if marker else 0))
    kept: List[str] = []
    used = len(header)
    for part in parts:
        candidate = used + 1 + len(part)
        if candidate > budget:
            break
        kept.append(part)
        used = candidate
    if not kept and not header.strip():
        return marker[:limit]
    body = "\n".join([header, *kept]) if kept else header
    if marker:
        body = f"{body.rstrip()}\n{marker}"
    if len(body) > limit:
        body = body[:max(0, limit - 1)].rstrip() + "…"
    return body


def _is_latin_word(word: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z'’\- ]*", word))


#: Quoted citations, inline code, URLs and e-mails are reader-facing text:
#: deterministic style checks must not rewrite words/numbers inside them.
_PROTECTED_SPAN_PATTERNS = (
    re.compile(r"`[^`\n]{0,800}`"),
    re.compile(r"“[^”\n]{0,800}”"),
    re.compile(r"‘[^’\n]{0,800}’"),
    re.compile(r"「[^」\n]{0,800}」"),
    re.compile(r"『[^』\n]{0,800}』"),
    re.compile(r'"[^"\n]{0,800}"'),
    re.compile(r"(?<![A-Za-z])'[^'\n]{0,800}'(?![A-Za-z])"),
    re.compile(r"https?://\S+", re.IGNORECASE),
    re.compile(r"www\.\S+", re.IGNORECASE),
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
)
MAX_PROTECTED_TERMS = 400


def _protected_spans(text: str, terms: Sequence[str] = ()) -> List[Tuple[int, int]]:
    spans: List[Tuple[int, int]] = []
    for pattern in _PROTECTED_SPAN_PATTERNS:
        spans.extend((match.start(), match.end()) for match in pattern.finditer(text))
    for term in list(terms)[:MAX_PROTECTED_TERMS]:
        term_text = str(term or "").strip()
        if len(term_text) < 2:
            continue
        if _is_latin_word(term_text):
            regex = re.compile(
                r"(?<![A-Za-z])" + re.escape(term_text) + r"(?![A-Za-z])",
                re.IGNORECASE)
        else:
            regex = re.compile(re.escape(term_text))
        spans.extend((match.start(), match.end()) for match in regex.finditer(text))
    return spans


def _mask_protected(text: str, terms: Sequence[str] = ()) -> str:
    if not text:
        return ""
    chars = list(text)
    for start, end in _protected_spans(text, terms):
        for index in range(max(0, start), min(len(chars), end)):
            if chars[index] not in "\n\r":
                chars[index] = " "
    return "".join(chars)


def _effective_protected_terms(
    terms: Sequence[str], guide: Mapping[str, Any],
) -> List[str]:
    """A banned word always wins over term/entity protection.

    Protecting a glossary source is a reader-facing exception, not a license
    to lose a deliberately banned word: if the same form is in
    ``banned_words``, it remains checkable.
    """
    banned = {str(word or "").strip().casefold()
              for word in guide.get("banned_words") or []}
    if not banned:
        return list(terms)
    return [term for term in terms
            if str(term or "").strip().casefold() not in banned]


def _protected_terms_from_state(state: Any) -> List[str]:
    """Registered glossary terms and entity/proper-name forms to protect."""
    if not isinstance(state, Mapping):
        return []
    terms: List[str] = []
    seen = set()

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if len(text) < 2:
            return
        key = text.casefold()
        if key in seen:
            return
        seen.add(key)
        terms.append(text)

    for entry in state.get("glossary") or []:
        if not isinstance(entry, Mapping):
            continue
        for key in ("source", "preferred", "target"):
            add(entry.get(key))
        # ``forbidden`` is the opposite of a protected term: it is a banned
        # translation that must stay visible to the style checks.
        for alias in entry.get("aliases") or []:
            add(alias)
    registry = state.get("entity_registry") or []
    if isinstance(registry, Mapping):
        registry = registry.get("records") or registry.get("entities") or []
    for record in registry:
        if not isinstance(record, Mapping):
            continue
        for key in ("source_form", "preferred_target", "observed_target"):
            add(record.get(key))
        for alias in record.get("aliases") or []:
            add(alias)
        for item in record.get("observations") or []:
            if isinstance(item, Mapping):
                add(item.get("target") or item.get("observed_target"))
    return terms


def _banned_hits(word: str, text: str) -> List[str]:
    if _is_latin_word(word):
        pattern = r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])"
        return [match.group(0) for match in re.finditer(pattern, text, re.IGNORECASE)]
    return [word] if word in text else []


def _style_finding(segment_index: int, *, kind: str, rule: str,
                   summary: str, explanation: str, recommendation: str,
                   source_span: Any, target_span: str, reason: str):
    from folith.engine.glossary_checks import _deterministic_finding

    return _deterministic_finding(
        segment_index, "actionable", "style_and_formatting", summary,
        explanation, recommendation,
        source_span=source_span, target_span=target_span, reason=reason,
        kind=kind, detected_text=target_span,
        rule_source=f"项目风格指南 · {rule}", detector="Project Style Guide")


def check_style_guide(
    src: str, tgt: str, value: Any, segment_index: int = 0,
    *, protected_terms: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """Deterministic project-style checks: banned words and number formatting.

    Quoted citations, inline code, URLs/e-mails and registered terms/proper
    names are masked before matching, so a deterministic style rule never asks
    the translator to rewrite protected text.
    """
    guide = normalize_style_guide(value)
    target = str(tgt or "")
    if not target:
        return []
    protected = _mask_protected(
        target, _effective_protected_terms(protected_terms, guide))
    findings: List[Dict[str, Any]] = []
    for word in list(guide.get("banned_words") or [])[:MAX_CHECK_FINDINGS]:
        hits = _banned_hits(word, protected)
        if not hits:
            continue
        span = hits[0]
        findings.append(_style_finding(
            segment_index, kind="project_style_banned_word", rule="禁用词",
            summary=f"译文使用了项目禁用词「{word}」",
            explanation=f"项目风格指南将「{word}」列为禁用词，当前译文命中 {len(hits)} 次。",
            recommendation=f"改用项目风格指南允许的替代表达，避开「{word}」。",
            source_span=word if word in str(src or "") else None,
            target_span=span, reason=f"项目禁用词「{word}」命中"))
        if len(findings) >= MAX_CHECK_FINDINGS:
            return findings

    rules = str(guide.get("numbers_units") or "").strip()
    lowered = rules.casefold()
    if any(marker in lowered for marker in _THOUSANDS_MARKERS):
        for match in _THOUSANDS_RE.finditer(protected):
            number = match.group(1)
            findings.append(_style_finding(
                segment_index, kind="project_style_number_format",
                rule="数字与单位（千分位）",
                summary="数字未按项目风格使用千分位",
                explanation=f"项目风格指南要求数字使用千分位，当前译文中的「{number}」没有分隔。",
                recommendation="按项目风格指南把数字写成千分位形式（例如 12,345）。",
                source_span=number if number in str(src or "") else None,
                target_span=number, reason=f"数字「{number}」缺少千分位"))
            if len(findings) >= MAX_CHECK_FINDINGS:
                return findings
    if any(marker in lowered for marker in _FULLWIDTH_MARKERS):
        for match in _ASCII_DIGIT_RUN_RE.finditer(protected):
            findings.append(_style_finding(
                segment_index, kind="project_style_number_format",
                rule="数字与单位（全半角）",
                summary="数字全半角与项目风格指南不符",
                explanation=f"项目风格指南要求全角数字，当前译文使用了半角「{match.group(0)}」。",
                recommendation="按项目风格指南改用全角数字。",
                source_span=match.group(0) if match.group(0) in str(src or "") else None,
                target_span=match.group(0), reason="数字应为全角"))
            if len(findings) >= MAX_CHECK_FINDINGS:
                return findings
    elif any(marker in lowered for marker in _HALFWIDTH_MARKERS):
        for match in _FULLWIDTH_DIGIT_RUN_RE.finditer(protected):
            findings.append(_style_finding(
                segment_index, kind="project_style_number_format",
                rule="数字与单位（全半角）",
                summary="数字全半角与项目风格指南不符",
                explanation=f"项目风格指南要求半角数字，当前译文使用了全角「{match.group(0)}」。",
                recommendation="按项目风格指南改用半角数字。",
                source_span=match.group(0) if match.group(0) in str(src or "") else None,
                target_span=match.group(0), reason="数字应为半角"))
            if len(findings) >= MAX_CHECK_FINDINGS:
                return findings
    return findings


def check_batch(
    sources: Sequence[str], targets: Sequence[str], value: Any,
    first_index: int = 0, *, protected_terms: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """Vector wrapper used by the review batch preparer."""
    findings: List[Dict[str, Any]] = []
    for offset, (src, tgt) in enumerate(zip(sources, targets)):
        findings.extend(check_style_guide(
            src, tgt, value, first_index + offset,
            protected_terms=protected_terms))
    return findings


def check_state_batch(
    sources: Sequence[str], targets: Sequence[str], state: Any,
    first_index: int = 0,
) -> List[Dict[str, Any]]:
    """Run style checks with the guide inherited through ``state.project_memory``."""
    memory = state.get("project_memory") if isinstance(state, Mapping) else {}
    guide = (memory or {}).get("style_guide") if isinstance(memory, Mapping) else {}
    if not guide:
        return []
    return check_batch(
        sources, targets, guide, first_index,
        protected_terms=_protected_terms_from_state(state))


def new_review_records(
    deterministic_findings: Sequence[Mapping[str, Any]],
    existing_findings: Sequence[Mapping[str, Any]],
    make_record,
) -> List[Dict[str, Any]]:
    """Project new deterministic style findings into review records, once.

    ``make_record`` is the core's review-record projector (kept outside this
    module to avoid importing core).  A style finding that is still open on the
    same segment/kind/span is not duplicated by a later review pass.
    """
    def key(item: Mapping[str, Any]):
        return (item.get("segment_id", item.get("segment_index")),
                str(item.get("kind") or ""), str(item.get("target_span") or ""))

    existing = {
        key(item) for item in existing_findings
        if isinstance(item, Mapping)
        and str(item.get("kind") or "").startswith("project_style_")
        and not item.get("resolved") and not item.get("dismissed")
    }
    records: List[Dict[str, Any]] = []
    for item in deterministic_findings:
        if not isinstance(item, Mapping):
            continue
        if not str(item.get("kind") or "").startswith("project_style_"):
            continue
        item_key = key(item)
        if item_key in existing:
            continue
        existing.add(item_key)
        records.append(make_record(dict(item)))
    return records


def _truncate_confirmed(rules: str, limit: int) -> str:
    marker = "（项目风格规则已截断）"
    limit = max(0, int(limit))
    if len(rules) <= limit:
        return rules
    budget = max(0, limit - len(marker) - 1)
    cut = rules[:budget]
    if "；" in cut:
        cut = cut.rsplit("；", 1)[0]
    body = f"{cut.rstrip('； ')}\n{marker}".strip()
    return body[:limit]


def effective_style_rules(state: Any, fallback: str = "", *,
                          explicit: str = "") -> str:
    """Resolve one prompt-visible style rule set for a task state.

    The task's persisted ``style_rules`` is authoritative (the translation
    pipeline already merged confirmed rules and the project guide into it).
    Older/imported tasks may only carry the project guide snapshot under
    ``project_memory.style_guide``; that guide is appended with the same
    bounded budget instead of being silently dropped.  An explicit override
    wins as the base but still receives a missing project guide.
    """
    state_map = state if isinstance(state, Mapping) else {}
    base = str(explicit or "").strip()
    if not base:
        base = str(state_map.get("style_rules") or "").strip()
    if not base:
        base = str(fallback or "").strip()
    memory = state_map.get("project_memory")
    guide = memory.get("style_guide") if isinstance(memory, Mapping) else None
    if guide and prompt_block(guide) and "【项目风格指南】" not in base:
        base = bounded_style_rules(base, guide)
    return base


def bounded_style_rules(
    confirmed_rules: str, guide: Any, *, max_chars: int = MAX_PROMPT_CHARS,
) -> str:
    """Merge confirmed style rules and a guide into one bounded prompt block.

    Confirmed rules win the budget: they are kept first and only then does the
    guide fill the remaining characters.  A guide that cannot fit is cut at a
    field/paragraph boundary and explicitly marked as truncated, so the model
    never receives an over-budget or silently half-sentence prompt block.
    """
    confirmed = str(confirmed_rules or "").strip()
    limit = max(0, int(max_chars))
    if len(confirmed) >= limit:
        return _truncate_confirmed(confirmed, limit)
    remaining = limit - (len(confirmed) + 1 if confirmed else 0)
    guide_text = prompt_block(
        guide, max_chars=remaining,
        truncated_marker="（项目风格指南已截断）") if remaining > 0 else ""
    if confirmed and guide_text:
        return (f"{confirmed}\n{guide_text}")[:limit]
    if confirmed:
        return confirmed[:limit]
    return guide_text[:limit]
