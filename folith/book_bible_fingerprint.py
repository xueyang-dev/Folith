"""Single source of truth for Book Bible rule, approval and evidence fingerprints.

Preview builders (``book_bible_ripple`` / ``book_bible_ops``), the CLI/workspace
preview envelopes and the commit coordinator (``book_bible_commit``) all call
these functions, so an unchanged preview is accepted by apply without mirroring
or rewriting fingerprints at the application boundary.  Pure, deterministic,
no state access and no new persisted fields.
"""
from __future__ import annotations

from dataclasses import is_dataclass
import hashlib
import json
import re
from typing import Any, Mapping

from . import book_bible_rules as _rules

__all__ = [
    "approval_fingerprint",
    "canonical",
    "coerce_rule_set",
    "digest",
    "normalize_rule_input",
    "normalize_scope",
    "occurrences_fingerprint",
    "rule_set_fingerprint",
    "stable_json",
]


def canonical(value: Any) -> Any:
    """Return a JSON-serialisable, deterministic projection of *value*."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [canonical(item) for item in value]
        return sorted(items, key=stable_json)
    if is_dataclass(value) and not isinstance(value, type):
        return {
            name: canonical(getattr(value, name, None))
            for name in sorted(value.__dataclass_fields__)
        }
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return canonical(value.to_dict())
        except Exception:  # noqa: BLE001 - fingerprint projection must be total
            pass
    return str(value)


def stable_json(value: Any) -> str:
    return json.dumps(canonical(value), ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()


def normalize_scope(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        match = re.fullmatch(r"from_chapter\s*[:=]\s*(\d+)", text, re.I)
        if match:
            return _rules.RuleScope(from_chapter=int(match.group(1)))
        match = re.fullmatch(r"through_chapter\s*[:=]\s*(\d+)", text, re.I)
        if match:
            return _rules.RuleScope(through_chapter=int(match.group(1)))
    return value


def normalize_rule_input(value: Any) -> Any:
    if isinstance(value, Mapping):
        normalized = dict(value)
        if "id" not in normalized and normalized.get("rule_id") is not None:
            normalized["id"] = normalized.get("rule_id")
        if "scope" in normalized:
            normalized["scope"] = normalize_scope(normalized["scope"])
        if isinstance(normalized.get("exceptions"), (list, tuple)):
            exceptions = []
            for item in normalized["exceptions"]:
                if isinstance(item, Mapping):
                    entry = dict(item)
                    if "scope" in entry:
                        entry["scope"] = normalize_scope(entry["scope"])
                    exceptions.append(entry)
                else:
                    exceptions.append(item)
            normalized["exceptions"] = exceptions
        for key in ("rules", "address_rules", "relations", "relation_facts",
                    "hard_constraints", "constraints"):
            if isinstance(normalized.get(key), (list, tuple)):
                normalized[key] = [normalize_rule_input(item)
                                   for item in normalized[key]]
        return normalized
    if isinstance(value, (list, tuple)):
        return [normalize_rule_input(item) for item in value]
    return value


def coerce_rule_set(value: Any) -> Any:
    if isinstance(value, (_rules.RuleSet, _rules.AddressRule,
                          _rules.RelationFact, _rules.HardConstraint)):
        return _rules._coerce_rule_set(value)
    try:
        return _rules._coerce_rule_set(normalize_rule_input(value))
    except (TypeError, ValueError):
        return _rules._coerce_rule_set(value)


def rule_set_fingerprint(rules: Any, *, approval: Any = None) -> str:
    """Stable fingerprint of a rule set (optionally bound to an approval)."""
    rule_set = coerce_rule_set(rules)
    payload: dict[str, Any] = {
        "rules": sorted(
            [canonical(item.to_dict()) for item in rule_set.rules],
            key=stable_json),
        "relations": sorted(
            [canonical(item.to_dict()) for item in rule_set.relations],
            key=stable_json),
        "hard_constraints": sorted(
            [canonical(item.to_dict()) for item in rule_set.hard_constraints],
            key=stable_json),
    }
    if approval is not None:
        payload["approval"] = canonical(approval)
    return digest(payload)


def approval_fingerprint(approval: Any) -> str:
    """Stable fingerprint of approval version and approved rule rows.

    Pending proposals are not production constraints and are deliberately not
    part of this digest; approved rules and the bound work-order identity are.
    """
    if approval is None:
        return ""
    if isinstance(approval, str):
        return approval
    if isinstance(approval, Mapping):
        selected: dict[str, Any] = {}
        if "schema_version" in approval:
            selected["schema_version"] = approval.get("schema_version")
        work_order = approval.get("work_order")
        if isinstance(work_order, Mapping):
            selected["work_order"] = {
                key: work_order.get(key)
                for key in ("order_id", "version", "status",
                            "approved_version")
                if key in work_order
            }
        rules = approval.get("approved_rules")
        if isinstance(rules, (list, tuple)):
            selected["approved_rules"] = [
                row if isinstance(row, Mapping) else row for row in rules
            ]
        proposals = approval.get("proposals")
        if isinstance(proposals, (list, tuple)):
            approved_proposals = [
                row for row in proposals
                if isinstance(row, Mapping)
                and str(row.get("status") or "").strip().casefold()
                == "approved"
            ]
            if approved_proposals:
                selected["approved_proposals"] = approved_proposals
        if selected:
            return digest(selected)
    return digest(approval)


def occurrences_fingerprint(occurrences: Any, *,
                            segments: Any = None) -> str:
    """Stable fingerprint of occurrence evidence records."""
    raw = list(occurrences or ()) if not isinstance(
        occurrences, (Mapping, str, bytes)) else [occurrences]
    entries = sorted(
        [canonical(item) for item in raw],
        key=stable_json)
    payload: dict[str, Any] = {"occurrences": entries}
    if segments is not None:
        payload["segments"] = canonical(segments)
    return digest(payload)
