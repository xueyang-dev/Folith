"""Shared detection of human-edited glossary entries from ``human_actions``."""
from __future__ import annotations

from typing import Any, Mapping

__all__ = [
    "HUMAN_GLOSSARY_ACTION_NAMES",
    "glossary_entry_changes",
    "human_modified_glossary_ids",
    "is_human_action",
    "legacy_modified_glossary_ids",
]

HUMAN_GLOSSARY_ACTION_NAMES = frozenset({
    "glossary_entry_added",
    "glossary_entry_updated",
    "glossary_status_updated",
})
USER_EDITABLE_GLOSSARY_FIELDS = (
    "preferred", "status", "domain", "note", "forbidden",
)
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


def _entry_field(entry: Mapping[str, Any], field: str) -> Any:
    if field == "preferred":
        return str(entry.get("preferred") or entry.get("target") or "").strip()
    if field == "forbidden":
        return tuple(
            str(item or "").strip()
            for item in entry.get("forbidden") or ()
            if str(item or "").strip()
        )
    return str(entry.get(field) or "").strip()


def glossary_entry_changes(before_entries: Any,
                           after_entries: Any) -> list[dict[str, Any]]:
    """User-visible panel edits between two glossary entry snapshots."""
    before: dict[str, Mapping[str, Any]] = {}
    for entry in before_entries or ():
        if not isinstance(entry, Mapping):
            continue
        entry_id = str(entry.get("id") or "").strip()
        if entry_id:
            before[entry_id] = entry
    changes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in after_entries or ():
        if not isinstance(entry, Mapping):
            continue
        entry_id = str(entry.get("id") or "").strip()
        if not entry_id or entry_id in seen:
            continue
        seen.add(entry_id)
        old = before.get(entry_id)
        if old is None:
            changes.append({
                "action": "glossary_entry_added",
                "finding_id": f"glossary:{entry_id}",
                "note": "在工作台术语面板新增术语条目",
                "previous_status": None,
                "new_status": str(entry.get("status") or ""),
            })
            continue
        if any(_entry_field(old, field) != _entry_field(entry, field)
               for field in USER_EDITABLE_GLOSSARY_FIELDS):
            changes.append({
                "action": "glossary_entry_updated",
                "finding_id": f"glossary:{entry_id}",
                "note": "在工作台术语面板修改术语条目",
                "previous_status": str(old.get("status") or ""),
                "new_status": str(entry.get("status") or ""),
            })
    return changes


def _preferred_value(entry: Mapping[str, Any]) -> str:
    return str(entry.get("preferred") or entry.get("target") or "").strip()


def _auto_source_preferreds(state: Mapping[str, Any]
                            ) -> dict[str, set[str]]:
    preferred: dict[str, set[str]] = {}

    def add(entry: Any) -> None:
        if not isinstance(entry, Mapping):
            return
        entry_id = str(entry.get("id") or "").strip()
        value = _preferred_value(entry)
        if entry_id and value:
            preferred.setdefault(entry_id, set()).add(value)

    for entry in state.get("auto_term_entries") or ():
        add(entry)
    for version in state.get("glossary_versions") or ():
        if not isinstance(version, Mapping):
            continue
        if str(version.get("frozen_by") or "").strip() != "auto":
            continue
        for entry in version.get("entries") or ():
            add(entry)
    return preferred


def legacy_modified_glossary_ids(state: Any,
                                 entries: Any = None) -> set[str]:
    """Saved entries whose preferred text differs from an automatic source.

    Deletion-protection only for old tasks without ``human_actions`` records;
    it does not confirm entries or write anything back.
    """
    if not isinstance(state, Mapping):
        return set()
    auto_preferred = _auto_source_preferreds(state)
    if not auto_preferred:
        return set()
    saved_entries = entries if entries is not None else state.get("glossary")
    modified: set[str] = set()
    for entry in saved_entries or ():
        if not isinstance(entry, Mapping):
            continue
        entry_id = str(entry.get("id") or "").strip()
        if not entry_id or entry_id not in auto_preferred:
            continue
        if _preferred_value(entry) not in auto_preferred[entry_id]:
            modified.add(entry_id)
    return modified
