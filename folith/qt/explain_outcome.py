"""Classify an empty AI-explanation response and build its diagnostic log line (#887).

The model transport keeps a few facts on :class:`folith.llm_response.ResponseText`.
This module turns them into one stable failure code the panel translates, and one
line for the runtime log.  It owns no Qt and no job state.
"""
from __future__ import annotations

from typing import Any

EMPTY_CONTENT = "empty_content"
REASONING_ONLY = "reasoning_only"
LENGTH = "length"
FILTERED = "filtered"

_TRUNCATED_REASONS = {"length", "max_tokens", "max_output_tokens", "max_output"}


def diagnostics(response: Any) -> dict[str, Any]:
    """Facts about the empty answer; every field is measured, never inferred."""
    return {
        "response_chars": len(str(response or "")),
        "finish_reason": str(getattr(response, "finish_reason", "") or ""),
        "filtered": bool(getattr(response, "filtered", False)),
        "reasoning_chars": int(getattr(response, "reasoning_chars", 0) or 0),
    }


def classify(response: Any) -> str:
    """Return the cause code for an answer whose text is empty."""
    facts = diagnostics(response)
    if facts["filtered"]:
        return FILTERED
    if facts["finish_reason"].lower() in _TRUNCATED_REASONS:
        return LENGTH
    if facts["reasoning_chars"] > 0:
        return REASONING_ONLY
    return EMPTY_CONTENT


def log_line(failure: str, response: Any) -> str:
    facts = diagnostics(response)
    return (
        f"ai_explain empty response: failure={failure} "
        f"response_chars={facts['response_chars']} "
        f"finish_reason={facts['finish_reason']!r} "
        f"filtered={facts['filtered']} "
        f"reasoning_chars={facts['reasoning_chars']}")
