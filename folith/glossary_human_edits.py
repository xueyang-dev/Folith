"""Shared detection of human-edited glossary entries from ``human_actions``."""
from __future__ import annotations

from typing import Any, Mapping

__all__ = [
    "HUMAN_GLOSSARY_ACTION_NAMES",
    "human_modified_glossary_ids",
    "is_human_action",
]

HUMAN_GLOSSARY_ACTION_NAMES = frozenset({
    "glossary_entry_updated",
    "glossary_status_updated",
})
_NON_HUMAN_ACTOR_TOKENS = frozenset({
    "pipeline", "source_update", "system", "worker", "auto", "auto_repair",
    "deterministic", "scheduler", "model", "llm", "ai", "assistant", "bot",
    "gpt", "claude", "deepseek", "agent", "rule", "mcp",
    "系统", "自动", "自动流程", "模型", "规则",
})


def is_human_action(action: Mapping[str, Any]) -> bool:
    """Whether one ``human_actions`` row was written by a human actor."""
    actor_type = str(action.get("actor_type") or "").strip().casefold()
    if actor_type and actor_type not in {"human", "user"}:
        return False
    actor = str(action.get("actor") or "").strip().casefold()
    if not actor:
        return False
    if actor in _NON_HUMAN_ACTOR_TOKENS:
        return False
    for token in _NON_HUMAN_ACTOR_TOKENS:
        if actor.startswith(f"{token}:") or actor.startswith(f"{token}_") \
                or actor.startswith(f"{token}-"):
            return False
    return True


def human_modified_glossary_ids(state: Any) -> set[str]:
    """Glossary entry ids with a human edit record in ``human_actions``."""
    if not isinstance(state, Mapping):
        return set()
    modified: set[str] = set()
    for action in state.get("human_actions") or ():
        if not isinstance(action, Mapping):
            continue
        if str(action.get("action") or "").strip() \
                not in HUMAN_GLOSSARY_ACTION_NAMES:
            continue
        finding_id = str(action.get("finding_id") or "").strip()
        if not finding_id.startswith("glossary:"):
            continue
        entry_id = finding_id[len("glossary:"):]
        if entry_id and is_human_action(action):
            modified.add(entry_id)
    return modified
