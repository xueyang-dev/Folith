"""Response text with the provider facts needed to explain an empty answer.

``core.call_llm`` historically returned only the stripped content string, so an
empty answer lost the reason (``finish_reason=length``, a safety filter, or a
reasoning-only message).  ``ResponseText`` is still a ``str`` — every caller and
serializer keeps working — but it carries the few diagnostics the AI-explanation
UI may need to show a readable failure instead of a blank panel (#887).
"""
from __future__ import annotations

from typing import Any


class ResponseText(str):
    """A normal string plus the provider's final-response diagnostics."""

    def __new__(cls, text: Any = "", *, finish_reason: Any = "",
                filtered: bool = False, reasoning_chars: int = 0):
        value = super().__new__(cls, str(text or ""))
        value.finish_reason = str(finish_reason or "")
        value.filtered = bool(filtered)
        value.reasoning_chars = max(0, int(reasoning_chars or 0))
        return value


def _finish_reason(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def openai_response_text(response: Any) -> ResponseText:
    """Content text plus finish/refusal/reasoning facts from an OpenAI response."""
    choice = response.choices[0]
    message = choice.message
    content = (getattr(message, "content", None) or "").strip()
    reasoning = getattr(message, "reasoning_content", None)
    refusal = getattr(message, "refusal", None)
    finish = _finish_reason(getattr(choice, "finish_reason", ""))
    filtered = bool(refusal) or finish.lower() == "content_filter"
    return ResponseText(
        content, finish_reason=finish, filtered=filtered,
        reasoning_chars=len(reasoning) if isinstance(reasoning, str) else 0)


# Gemini finish reasons that mean the provider withheld the text rather than
# simply producing no content.  ``BLOCKLIST``/``PROHIBITED_CONTENT`` are already
# covered by the BLOCK/PROHIBITED substrings, but list them for audit clarity.
_GEMINI_FILTERED_REASONS = frozenset({
    "SAFETY", "RECITATION", "SPII", "BLOCKLIST",
    "PROHIBITED", "PROHIBITED_CONTENT",
})


def gemini_response_text(response: Any) -> ResponseText:
    """Content text plus finish/block facts from a Gemini response.

    The SDK's ``response.text`` property raises ``ValueError`` when the
    candidate was blocked or has no text parts.  That is exactly the filtered
    case this module must classify, not an exception for the caller.
    """
    try:
        raw_content = getattr(response, "text", None)
    except (ValueError, AttributeError, RuntimeError, TypeError):
        raw_content = None
    content = str(raw_content or "").strip()
    candidates = getattr(response, "candidates", None) or []
    finish = _finish_reason(getattr(candidates[0], "finish_reason", "")) if candidates else ""
    feedback = getattr(response, "prompt_feedback", None)
    block = _finish_reason(getattr(feedback, "block_reason", "")) if feedback else ""
    finish_upper = finish.upper()
    filtered = bool(block) or any(
        token in finish_upper for token in _GEMINI_FILTERED_REASONS)
    return ResponseText(content, finish_reason=finish or block, filtered=filtered)
