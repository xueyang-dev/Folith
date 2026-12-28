"""Capability rubric evaluation format, deterministic checks and judges (#975)."""
from .contract import (
    CAPABILITIES, CAPABILITY_KEYS, FAILURE_ATTRIBUTIONS, FAILURE_ATTRIBUTION_KEYS,
    SCHEMA_VERSION, CapabilityItemError, load_hypotheses, load_items,
    validate_capability_item, validate_items,
)
from .deterministic import score_assertion, score_deterministic
from .judges import (
    DEFAULT_JUDGE_SPECS, JudgeConfigurationError, build_judge_prompt,
    score_judge, score_rubric, validate_judge_response, validate_judge_specs,
)
from .scorer import score_item, score_items, summarize_results

__all__ = [
    "CAPABILITIES", "CAPABILITY_KEYS", "FAILURE_ATTRIBUTIONS",
    "FAILURE_ATTRIBUTION_KEYS", "SCHEMA_VERSION", "CapabilityItemError",
    "load_hypotheses", "load_items", "validate_capability_item",
    "validate_items", "score_assertion", "score_deterministic",
    "DEFAULT_JUDGE_SPECS", "JudgeConfigurationError", "build_judge_prompt",
    "score_judge", "score_rubric", "validate_judge_response",
    "validate_judge_specs", "score_item", "score_items", "summarize_results",
]
