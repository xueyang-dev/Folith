"""Canonical protocol for translation-model responses.

The translation runtime has one acceptance point for model output.  A response
is either converted into exactly ``expected`` non-empty texts or rejected with
an explicit reason; callers must never recover by treating the raw response as
translation text.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence


_TEXT_KEYS = ("translation", "target", "text", "译文", "翻译", "content")
_EXPLANATION_PREFIX = re.compile(
    r"^(?:以下是(?:译文|翻译)|下面是(?:译文|翻译)|译文如下|"
    r"here(?:'s| is) the translation|translation)\s*[:：]",
    re.IGNORECASE,
)
_NUMBERED_LINE = re.compile(r"^\s*(\d+)[.)、]\s*(.*?)\s*$")


@dataclass
class TranslationProtocolError(ValueError):
    """A model response failed the translation response contract."""

    code: str
    expected: int
    excerpt: str = ""
    affected_indexes: tuple = ()
    localized: bool = False
    parsed_items: Optional[List[str]] = None

    def __str__(self) -> str:  # pragma: no cover - exercised through callers
        detail = f"；响应预览：{self.excerpt[:160]!r}" if self.excerpt else ""
        return f"翻译响应协议错误（{self.code}，期望 {self.expected} 项）{detail}"


def _excerpt(response: Any) -> str:
    return str(response or "").strip()[:500]


def _error(code: str, expected: int, response: Any) -> TranslationProtocolError:
    return TranslationProtocolError(code, expected, _excerpt(response))


def _strip_code_fence(value: str) -> tuple[str, bool]:
    match = re.match(r"^\s*```(?:json|text|plaintext)?\s*\n?", value,
                     flags=re.IGNORECASE)
    if not match:
        return value.strip(), False
    candidate = value[match.end():]
    closing = re.search(r"\n?\s*```\s*$", candidate)
    if not closing:
        raise TranslationProtocolError("unclosed_markdown_wrapper", 1, value[:500])
    return candidate[:closing.start()].strip(), True


def _item_text(item: Any, expected: int, response: Any, *,
               allow_empty: bool = False) -> str:
    text_key = False
    if isinstance(item, str):
        text = item.strip()
    elif isinstance(item, dict):
        # The legacy array-of-objects form remains accepted, but arbitrary
        # objects are not silently converted by taking their first value.
        text_key = any(key in item for key in _TEXT_KEYS)
        values = [item.get(key) for key in _TEXT_KEYS]
        text = next((value.strip() for value in values
                     if isinstance(value, str) and value.strip()), "")
    else:
        text = ""
    if not text:
        if allow_empty and (isinstance(item, str) or (isinstance(item, dict) and text_key)):
            return ""
        raise _error("empty_item_or_unsupported_item", expected, response)
    return text


#: A tolerant prefix is a short lead-in ("以下是译文："), never a paragraph of prose.
_MAX_TRANSPORT_PREFIX_CHARS = 120

_JSON_START_RE = re.compile(r"[\[{]")

#: 允许出现在 JSON 之前的「引导语」结尾：换行、冒号（中英文）或行首。
_LEAD_IN_TAIL_RE = re.compile(r"(?:[:：]|\n)\s*$")

#: 引导语末尾就是 Markdown 代码围栏的开头时，JSON 后面的闭合围栏属于同一个
#: 包装，不是「括号两侧的正文」。模型最常见的回复就是「一句引导 + ```json」。
_FENCE_OPEN_TAIL_RE = re.compile(r"```(?:json|text|plaintext)?\s*$", re.IGNORECASE)
_FENCE_CLOSE_LEAD_RE = re.compile(r"^\s*```\s*$")


def _looks_like_translation_envelope(value: Any) -> bool:
    """Could the transport layer legitimately have produced this JSON value?

    A bare ``[1]`` or ``[12]`` inside prose decodes as a JSON array of numbers;
    it is a citation, not an envelope, and treating it as one replaces the
    paragraph with an error ("empty_item_or_unsupported_item") or, for a
    bracketed string such as ``["quoted"]``, silently with ``quoted`` (#673).
    """
    if isinstance(value, list):
        return all(
            isinstance(item, str)
            or (isinstance(item, dict)
                and any(isinstance(item.get(key), str) for key in _TEXT_KEYS))
            for item in value)
    if isinstance(value, dict):
        if isinstance(value.get("translations"), list):
            return True
        keys = [str(key) for key in value]
        return bool(keys) and all(key.isdigit() for key in keys)
    return False


def _decode_json(candidate: str, expected: int = 1) -> Optional[Any]:
    """Decode a whole-payload JSON value, tolerating a short lead-in wrapper.

    The strict attempt is the canonical contract.  The tolerant scan exists for
    providers that prepend one sentence (and often a Markdown fence) before the
    payload; it only accepts a decode that behaves like transport output:

    * the decode is a translation envelope (array of texts / translations
      object), never an inline ``[1]`` or ``["quoted"]`` from prose;
    * the lead-in before it is short (≤ :data:`_MAX_TRANSPORT_PREFIX_CHARS`) and
      ends a line, a colon-like lead-in ("以下是译文：") or an opening fence;
    * the payload is not surrounded by prose.  A closing fence that matches the
      lead-in's opening fence is part of the wrapper, not prose.  For a single
      segment (``expected == 1``) text after a lead-in-wrapped payload means the
      brackets were citations inside the paragraph; for a multi-segment
      response trailing chatter is still tolerated (the old behaviour).
    """
    try:
        return json.loads(candidate)
    except (TypeError, ValueError):
        pass
    decoder = json.JSONDecoder()
    for match in _JSON_START_RE.finditer(candidate):
        if match.start() > _MAX_TRANSPORT_PREFIX_CHARS:
            break
        lead_in = candidate[:match.start()]
        fenced_lead_in = bool(_FENCE_OPEN_TAIL_RE.search(lead_in))
        if lead_in.strip() and not fenced_lead_in \
                and not _LEAD_IN_TAIL_RE.search(lead_in):
            continue
        try:
            value, end = decoder.raw_decode(candidate[match.start():])
        except (TypeError, ValueError):
            continue
        trailing = candidate[match.start() + end:]
        if fenced_lead_in and _FENCE_CLOSE_LEAD_RE.match(trailing):
            trailing = ""
        if not value or not _looks_like_translation_envelope(value):
            # `[]` / `{}` are never a payload *found inside prose*: an explicit
            # empty envelope is handled by the strict path above (and reported
            # as `wrong_item_count` there), while "默认参数为：[]" is a sentence.
            continue
        if trailing.strip() and expected <= 1 and lead_in.strip():
            # 「引导语 + JSON + 正文」在单段里就是正文里的引用，不是传输层。
            continue
        return value
    return None


def _array_items(value: Sequence[Any], expected: int, response: Any, *,
                 allow_empty: bool = False) -> List[str]:
    if len(value) != expected:
        raise _error("wrong_item_count", expected, response)
    if any(isinstance(item, dict) and "index" in item for item in value):
        indexes = []
        for item in value:
            index = item.get("index") if isinstance(item, dict) else None
            if isinstance(index, bool) or not isinstance(index, int):
                raise _error("missing_translation_index", expected, response)
            indexes.append(index)
        if indexes not in (list(range(expected)), list(range(1, expected + 1))):
            raise _error("translation_indexes_not_sequential", expected, response)
    return [_item_text(item, expected, response, allow_empty=allow_empty)
            for item in value]


def _object_items(value: Dict[str, Any], expected: int, response: Any, *,
                  allow_empty: bool = False) -> List[str]:
    translations = value.get("translations")
    if isinstance(translations, list):
        if len(translations) != expected:
            raise _error("wrong_item_count", expected, response)
        output: List[str] = []
        indexes = []
        for item in translations:
            if not isinstance(item, dict):
                raise _error("unsupported_structured_item", expected, response)
            index = item.get("index")
            if isinstance(index, bool) or not isinstance(index, int):
                raise _error("missing_translation_index", expected, response)
            indexes.append(index)
            output.append(_item_text(item, expected, response,
                                     allow_empty=allow_empty))
        if indexes != list(range(expected)):
            raise _error("translation_indexes_not_sequential", expected, response)
        return output

    # Numeric-key objects were emitted by older compatible endpoints.  Keep
    # this narrow compatibility path; arbitrary objects are transport errors.
    if all(str(index) in value for index in range(1, expected + 1)) \
            and len(value) == expected:
        return [_item_text(value[str(index)], expected, response,
                           allow_empty=allow_empty)
                for index in range(1, expected + 1)]
    raise _error("unsupported_structured_shape", expected, response)


def _numbered_items(candidate: str, expected: int, response: Any, *,
                    allow_empty: bool = False) -> Optional[List[str]]:
    lines = candidate.splitlines()
    matched_rows: List[tuple[int, int, str]] = []
    for line_idx, line in enumerate(lines):
        match = _NUMBERED_LINE.match(line)
        if match:
            matched_rows.append((line_idx, int(match.group(1)), match.group(2).strip()))
    if not matched_rows:
        return None
    indexes = [row[1] for row in matched_rows]
    if indexes != list(range(1, expected + 1)):
        raise _error("wrong_numbered_items", expected, response)
    # Preserve continuation lines sitting between numbered items instead of
    # silently truncating them; trailing chatter after a blank line past the
    # last item is still ignored.
    output: List[str] = []
    for pos, (start_line, _num, first_text) in enumerate(matched_rows):
        end_line = matched_rows[pos + 1][0] if pos + 1 < len(matched_rows) else len(lines)
        parts = [first_text] if first_text else []
        for cont in lines[start_line + 1:end_line]:
            stripped = cont.strip()
            if not stripped:
                if pos + 1 == len(matched_rows):
                    break
                continue
            if pos + 1 < len(matched_rows):
                parts.append(stripped)
        output.append("\n".join(parts).strip())
    if any(not item for item in output) and not allow_empty:
        raise _error("empty_item", expected, response)
    return output


def _check_response_alignment(items: List[str], expected: int, response: Any, *,
                              sources: Optional[Sequence[str]],
                              target_lang: str,
                              check_cross_segment: bool = True,
                              check_ordinal_echo: bool = True) -> List[str]:
    if sources is None or len(sources) != expected:
        return items
    from folith import batch_alignment as _batch_alignment
    report = _batch_alignment.detect_batch_alignment_issues(
        sources, items, target_lang=target_lang,
        check_cross_segment=check_cross_segment,
        check_ordinal_echo=check_ordinal_echo)
    if report["ok"]:
        return items
    err = _error(report["error_code"], expected, response)
    err.affected_indexes = tuple(report["affected_indexes"])
    err.localized = bool(report["localized"])
    err.parsed_items = list(items)
    raise err


def parse_translation_response(response: Any, expected: int, *,
                               allow_empty_items: bool = False,
                               sources: Optional[Sequence[str]] = None,
                               target_lang: str = "",
                               check_cross_segment: bool = True,
                               check_ordinal_echo: bool = True) -> List[str]:
    """Parse one response into exactly ``expected`` translation strings.

    Accepted forms are the canonical JSON array, the explicit
    ``{"translations": [{"index": 0, "text": "..."}]}`` envelope, the
    legacy numeric-key object, numbered lines, and plain text for a single
    segment.  JSON/Markdown/explanation wrappers never become a target string.
    When ``sources`` is supplied, deterministic batch-alignment checks reject
    control-tag leaks, pure-number expansions, equal-length shifts/merges, and
    repeated prompt-ordinal echoes.
    """
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 1:
        raise ValueError("expected must be a positive integer")
    if not isinstance(response, str) or not response.strip():
        if allow_empty_items and expected == 1 and isinstance(response, str):
            return [""]
        raise _error("empty_response", expected, response)
    raw = response.strip()
    candidate, fenced = _strip_code_fence(raw)
    decoded = _decode_json(candidate, expected=expected)
    if decoded is not None:
        if isinstance(decoded, list):
            items = _array_items(decoded, expected, response,
                                 allow_empty=allow_empty_items)
            return _check_response_alignment(
                items, expected, response, sources=sources,
                target_lang=target_lang,
                check_cross_segment=check_cross_segment,
                check_ordinal_echo=check_ordinal_echo)
        if isinstance(decoded, dict):
            items = _object_items(decoded, expected, response,
                                  allow_empty=allow_empty_items)
            return _check_response_alignment(
                items, expected, response, sources=sources,
                target_lang=target_lang,
                check_cross_segment=check_cross_segment,
                check_ordinal_echo=check_ordinal_echo)
        raise _error("unsupported_json_shape", expected, response)

    # A single numbered line could be the translation itself (e.g. a
    # heading); there is no sequence to distinguish it from a wrapper.
    numbered = (_numbered_items(candidate, expected, response,
                                allow_empty=allow_empty_items)
                if expected > 1 else None)
    if numbered is not None:
        return _check_response_alignment(
            numbered, expected, response, sources=sources,
            target_lang=target_lang,
            check_cross_segment=check_cross_segment,
            check_ordinal_echo=check_ordinal_echo)
    if expected != 1:
        raise _error("missing_structured_response", expected, response)
    if fenced:
        raise _error("markdown_wrapper_without_json", expected, response)
    if candidate.startswith(("[", "{")):
        raise _error("unparseable_transport_wrapper", expected, response)
    if _EXPLANATION_PREFIX.match(candidate):
        raise _error("explanation_prefix", expected, response)
    return _check_response_alignment(
        [candidate], expected, response, sources=sources,
        target_lang=target_lang,
        check_cross_segment=check_cross_segment,
        check_ordinal_echo=check_ordinal_echo)


def parse_translation_array(response: Any, expected: int, *,
                            allow_empty_items: bool = False,
                            sources: Optional[Sequence[str]] = None,
                            target_lang: str = "") -> Optional[List[str]]:
    """Compatibility wrapper returning ``None`` instead of raising."""
    try:
        return parse_translation_response(
            response, expected, allow_empty_items=allow_empty_items,
            sources=sources, target_lang=target_lang)
    except (TranslationProtocolError, ValueError):
        return None


def json_schema_for_translations(expected: int) -> Dict[str, Any]:
    """Return a provider-neutral strict envelope schema for native JSON output."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "folith_translations",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "translations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "index": {"type": "integer", "minimum": 0},
                                "text": {"type": "string", "minLength": 1},
                            },
                            "required": ["index", "text"],
                        },
                        "minItems": expected,
                        "maxItems": expected,
                    },
                },
                "required": ["translations"],
            },
        },
    }
