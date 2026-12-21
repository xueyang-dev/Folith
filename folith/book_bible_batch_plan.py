"""Pure row-level revalidation and planning for Book Bible previews (#944 PR-A).

``revalidate_preview_rows(preview, context)`` takes a previously computed
ripple/unification preview plus an in-memory snapshot of the live task state
and returns a deterministic plan of rows that may be applied and rows that
must be skipped with a stable reason code and a Chinese explanation.

The function is deliberately pure:

* no file reads/writes, no task state mutation, no candidate creation, no model
  calls and no persistence;
* global rule/evidence/approval fingerprint changes reject the whole preview;
* per-row UID, baseline, protection (CAT draft, pending candidate, locked,
  confirmed, edited, read-only, excluded, reviewed), source-quality, evidence
  and decision conflicts skip only that row;
* rows are ordered deterministically, aggregated by segment + translation
  baseline and keep every finding/issue ID;
* the selected subset (when supplied) is honored; unselected rows are reported
  separately and never applied.

The existing helpers in :mod:`folith.book_bible_guard` are reused for
protection, impact tiering, authorization and issue aggregation.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Optional

from . import book_bible_guard as _guard

__all__ = [
    "PreviewPlan",
    "revalidate_preview_rows",
    "plan_preview_rows",
    "classify_preview_tier",
]

#: Baseline fields shared with ``translation_candidates.pair_signature``.
_BASELINE_FIELDS = (
    "source", "target", "reviewed", "review_status", "target_provenance",
    "from_tm", "excluded", "human_accepted", "accepted_target",
)
_BOOL_BASELINE = frozenset({"reviewed", "from_tm", "excluded", "human_accepted"})

_RULE_META_KEYS = {
    "rule_fingerprint": "fingerprint",
    "rules_fingerprint": "fingerprint",
    "rule_digest": "fingerprint",
    "rules_digest": "fingerprint",
    "rule_hash": "fingerprint",
    "rules_hash": "fingerprint",
    "rule_version": "version",
    "rules_version": "version",
    "approved_rules_version": "version",
    "approval_version": "version",
    "approval_fingerprint": "approval",
    "rules_approval_fingerprint": "approval",
    "rules_approval_version": "approval",
}
_EVIDENCE_META_KEYS = {
    "evidence_fingerprint": "fingerprint",
    "evidence_digest": "fingerprint",
    "evidence_hash": "fingerprint",
    "evidence_version": "version",
    "occurrence_fingerprint": "fingerprint",
    "occurrences_fingerprint": "fingerprint",
    "occurrence_digest": "fingerprint",
    "occurrences_digest": "fingerprint",
    "occurrence_version": "version",
    "occurrences_version": "version",
    "occurrence_hash": "fingerprint",
    "occurrences_hash": "fingerprint",
}

_REASON_DETAILS = {
    "segment_missing": "段落已不在任务中或已被删除，跳过。",
    "segment_uid_mismatch": "段落 UID 已变化，跳过。",
    "segment_uid_changed": "段落 UID 已变化，跳过。",
    "baseline_changed": "译文基线已变化，跳过。",
    "source_changed": "原文已变化，跳过。",
    "target_changed": "当前译文与预览前文本不一致，跳过。",
    "translation_changed": "译文在预览后已变化，跳过。",
    "review_state_changed": "审校/确认状态在预览后已变化，跳过。",
    "source_unconfirmed": "源文质量尚未确认，跳过。",
    "rules_changed": "规则或审批版本已变化，请重新查看涟漪预览。",
    "stale_preview": "规则或证据已变化，请重新查看涟漪预览。",
    "evidence_changed": "证据或出现记录已变化，请重新查看涟漪预览。",
    "stale_occurrence": "出现记录已过期（原文位置或引文不匹配），跳过。",
    "decision_changed": "当前规则决定与预览不一致，跳过。",
    "name_exception": "名称/规则例外，不自动改写。",
    "needs_review": "规则决定待核，不自动应用。",
    "already_ok": "译文已符合新决定，无需改写。",
    "protected": "段落受人工保护，跳过。",
    "cannot_align": "目标区间无法安全对齐，跳过。",
    "overlap": "目标区间重叠，无法安全应用，跳过。",
    "preview_mismatch": "预览内容与当前规则/译文不一致，跳过。",
    "verification_failed": "复验未通过，跳过并回到人工处理。",
    "not_selected": "人工未选择该行，未应用。",
    "excluded": "已排除段落，跳过。",
    "readonly": "只读段落，跳过。",
    "locked": "锁定段落，跳过。",
    "model_forbidden": "模型不得提交正文、批准开工或冻结交付。",
    "confirmation_required": "该影响面改动需要人工确认。",
    "preview_required": "全书级改动必须先走预览确认（复用 #794 预览确认）。",
    "stale_live_preview": "预览已变化，请重新查看修改预览。",
}


class PreviewPlan(dict):
    """Dict result with attribute access for both frontends and tests."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def to_dict(self) -> dict[str, Any]:
        return dict(self)


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _norm(value: Any) -> str:
    return _text(value).casefold().replace("-", "_").replace(" ", "_")


def _stable(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          default=str)
    except (TypeError, ValueError):
        return str(value)


def _fingerprint_value(value: Any) -> str:
    if isinstance(value, Mapping):
        return _stable(dict(value))
    if isinstance(value, (list, tuple, set, frozenset)):
        return _stable(list(value))
    return _text(value)


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return default
    for name in names:
        if hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return value
    return default


def _first_present(obj: Any, names: Sequence[str]) -> tuple[str, Any]:
    if isinstance(obj, Mapping):
        for name in names:
            if name in obj and obj[name] is not None:
                return name, obj[name]
        return "", None
    for name in names:
        if hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return name, value
    return "", None


def _meta_entries(obj: Any, keymap: Mapping[str, str]) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    if obj is None:
        return values
    for name, category in keymap.items():
        if isinstance(obj, Mapping):
            if name in obj and obj[name] is not None:
                values.setdefault(category, []).append(
                    _fingerprint_value(obj[name]))
        elif hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                values.setdefault(category, []).append(
                    _fingerprint_value(value))
    return values


def _meta_matches(preview_obj: Any, context_obj: Any,
                  keymap: Mapping[str, str]) -> tuple[bool, str]:
    """Compare preview vs live metadata; empty on either side is unchecked."""
    previous = _meta_entries(preview_obj, keymap)
    current = _meta_entries(context_obj, keymap)
    if not previous or not current:
        return True, ""
    shared = set(previous) & set(current)
    if shared:
        for category in sorted(shared):
            if sorted(set(previous[category])) != sorted(set(current[category])):
                return False, category
        return True, ""
    # Different alias spellings/categories cannot be compared reliably; the
    # matching category checks above handle the fingerprints that exist.
    return True, ""


def _row_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    if dataclasses.is_dataclass(row) and not isinstance(row, type):
        return {field.name: getattr(row, field.name)
                for field in dataclasses.fields(row)}
    if hasattr(row, "__dict__"):
        return {key: value for key, value in vars(row).items()
                if not key.startswith("_")}
    return {}


def _preview_rows(preview: Any, context: Any) -> list[Any]:
    if preview is None:
        return []
    if isinstance(preview, Mapping):
        for key in ("rows", "changes", "items", "applicable"):
            value = preview.get(key)
            if isinstance(value, (list, tuple)):
                return list(value)
        if hasattr(preview, "applicable"):
            return list(preview.applicable or ())
        # RipplePreview-like mapping of categories only.
        return []
    if hasattr(preview, "applicable"):
        return list(getattr(preview, "applicable", ()) or ())
    if isinstance(preview, (list, tuple)):
        return list(preview)
    return []


def _preview_diffs(preview: Any) -> dict[str, Any]:
    raw = _get(preview, "diffs", "diff", default=None)
    if isinstance(raw, Mapping):
        return {str(key): value for key, value in raw.items()}
    result: dict[str, Any] = {}
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for diff in raw:
            uid = _text(_get(diff, "segment_uid", "uid", default=""))
            if uid:
                result[uid] = diff
    return result


def _row_baseline(row: Any) -> Any:
    return _get(row, "baseline", "pair_baseline", "pair_signature",
                "signature", "current_baseline", default=None)


def _row_before(row: Any) -> Optional[str]:
    value = _get(row, "before", "old_text", "target_before",
                 "previous_target", default=None)
    return None if value is None else str(value)


def _row_after(row: Any) -> Optional[str]:
    value = _get(row, "after", "new_text", "target_after", "candidate_target",
                 "candidate_target_text", default=None)
    return None if value is None else str(value)


def _row_finding_ids(row: Any) -> list[str]:
    raw = _get(row, "finding_ids", "issue_ids", "finding_id", "issue_id",
               default=None)
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, Iterable):
        output: list[str] = []
        seen: set[str] = set()
        for item in raw:
            text = _text(item)
            if text and text not in seen:
                seen.add(text)
                output.append(text)
        return output
    text = _text(raw)
    return [text] if text else []


def _pair_signature(pair: Mapping[str, Any]) -> dict[str, Any]:
    signature: dict[str, Any] = {}
    for field in _BASELINE_FIELDS:
        value = pair.get(field)
        if field in _BOOL_BASELINE:
            signature[field] = bool(value)
        elif value is None:
            signature[field] = ""
        else:
            signature[field] = str(value)
    return signature


def _normalized_baseline(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    for field in _BASELINE_FIELDS:
        if field not in raw:
            continue
        value = raw.get(field)
        if field in _BOOL_BASELINE:
            out[field] = bool(value)
        elif value is None:
            out[field] = ""
        else:
            out[field] = str(value)
    return out


def _baseline_diff(row_baseline: Any, current: Mapping[str, Any]) -> tuple[bool, str, str]:
    """Return (mismatch, primary_reason, detail)."""
    if row_baseline is None:
        return False, "", ""
    if isinstance(row_baseline, Mapping):
        normalized = _normalized_baseline(row_baseline)
        if not normalized:
            return (normalized != current), "baseline_changed", "译文基线已变化。"
        for field in _BASELINE_FIELDS:
            if field not in normalized:
                continue
            if normalized[field] != current.get(field):
                if field == "source":
                    sub = "source_changed"
                elif field == "target":
                    sub = "target_changed"
                elif field in {"reviewed", "review_status", "human_accepted",
                               "accepted_target"}:
                    sub = "review_state_changed"
                elif field == "excluded":
                    sub = "excluded"
                else:
                    sub = "baseline_changed"
                return True, "baseline_changed", f"基线字段 {field} 已变化（{sub}）。"
        return False, "", ""
    # String/opaque baseline: accept canonical JSON/target representations.
    raw = _text(row_baseline)
    if not raw:
        return False, "", ""
    candidates = {
        _stable(current),
        _text(current.get("source")),
        _text(current.get("target")),
    }
    if raw in candidates:
        return False, "", ""
    return True, "baseline_changed", "译文基线已变化。"


def _context_pairs(context: Any) -> tuple[Any, Any]:
    """Return (pairs, state-like container) from the context."""
    state = _get(context, "state", "working", "working_state", "snapshot",
                 "current", "task_state", default=None)
    pairs = _get(context, "pairs", default=None)
    if pairs is None and isinstance(state, Mapping):
        pairs = state.get("pairs")
    if pairs is None:
        pairs = _get(context, "segment_pairs", default=None)
    if pairs is None:
        single = _get(context, "pair", "current_pair", default=None)
        if single is not None:
            pairs = [single] if not isinstance(single, Mapping) or \
                "pairs" in single else single
    container = state if isinstance(state, Mapping) else context
    return pairs, container


def _pair_lookup(pairs: Any, uid: Any, index: Any) -> tuple[Optional[Mapping[str, Any]], Optional[str]]:
    """Find the current pair and its actual UID; mapping keys count as UID."""
    if isinstance(pairs, Mapping):
        if uid is not None and str(uid) in pairs and isinstance(
                pairs.get(str(uid)), Mapping):
            value = dict(pairs[str(uid)])
            actual = _text(_get(value, "segment_uid", "uid", default=""))
            return value, actual or str(uid)
        if index is not None and str(index) in pairs and isinstance(
                pairs.get(str(index)), Mapping):
            value = dict(pairs[str(index)])
            actual = _text(_get(value, "segment_uid", "uid", default=""))
            return value, actual or str(index)
        for key, value in pairs.items():
            if not isinstance(value, Mapping):
                continue
            value_uid = _text(_get(value, "segment_uid", "uid", default=""))
            value_index = _get(value, "segment_index", "index", default=None)
            if uid is not None and value_uid and str(uid) == value_uid:
                return dict(value), value_uid
            if uid is None and index is not None and value_index is not None \
                    and str(value_index) == str(index):
                return dict(value), value_uid or str(key)
        return None, None
    if isinstance(pairs, Sequence) and not isinstance(pairs, (str, bytes)):
        if isinstance(index, int) and not isinstance(index, bool) \
                and 0 <= index < len(pairs) and isinstance(pairs[index], Mapping):
            pair = dict(pairs[index])
            actual = _text(_get(pair, "segment_uid", "uid", default=""))
            return pair, actual or None
        if uid is not None:
            for pair in pairs:
                if not isinstance(pair, Mapping):
                    continue
                actual = _text(_get(pair, "segment_uid", "uid", default=""))
                if actual and actual == str(uid):
                    return dict(pair), actual
        return None, None
    return None, None


def _has_entries(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (str, bytes)):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, frozenset)):
        return bool(value)
    if isinstance(value, Iterable):
        try:
            return bool(list(value))
        except TypeError:
            return True
    return True


def _value_from(obj: Any, names: Sequence[str]) -> Any:
    first = None
    if obj is None:
        return None
    for name in names:
        value = _get(obj, name, default=None)
        if value is None:
            continue
        if first is None:
            first = value
        if _has_entries(value):
            return value
    return first


def _drafts_from(context: Any, state: Any) -> Any:
    names = ("drafts", "translation_drafts", "unsaved_drafts", "draft_map")
    context_value = _value_from(context, names)
    if _has_entries(context_value):
        return context_value
    if isinstance(state, Mapping):
        state_value = _value_from(state, ("translation_drafts", "drafts",
                                          "unsaved_drafts"))
        if _has_entries(state_value):
            return state_value
    return context_value


def _pending_from(context: Any, state: Any) -> Any:
    names = ("pending_candidates", "translation_candidates", "candidates",
             "pending_candidate_ids")
    context_value = _value_from(context, names)
    if _has_entries(context_value):
        return context_value
    if isinstance(state, Mapping):
        state_value = _value_from(state, ("pending_candidates",
                                          "translation_candidates"))
        if _has_entries(state_value):
            return state_value
    return context_value


def _source_quality_blocked(context: Any, state: Any, row: Mapping[str, Any],
                           pair: Mapping[str, Any], uid: Any,
                           index: Any) -> bool:
    row_flag = _get(row, "source_unconfirmed", "source_quality_blocked",
                    "quality_blocked", default=None)
    if row_flag is True:
        return True
    if _get(row, "source_quality_ok", "source_quality_valid",
            default=None) is False:
        return True
    for obj in (row, pair):
        if _get(obj, "source_unconfirmed", "source_quality_blocked",
                default=None) is True:
            return True
    blocked_sets: list[Any] = []
    for obj in (context, state):
        for name in ("blocked_source_indexes", "source_unconfirmed_indexes",
                     "source_quality_blocked_indexes",
                     "unconfirmed_source_segments",
                     "blocked_source_segments"):
            value = _get(obj, name, default=None)
            if value is not None:
                blocked_sets.append(value)
    for values in blocked_sets:
        if isinstance(values, (str, bytes)):
            values = [values]
        if isinstance(values, Mapping):
            if uid is not None and (
                    values.get(str(uid)) or values.get(uid)):
                return True
            if index is not None and (values.get(index)
                                      or values.get(str(index))):
                return True
            continue
        if isinstance(values, Iterable):
            for item in values:
                if item is True:
                    return True
                if index is not None and str(item) == str(index):
                    return True
                if uid is not None and str(item) == str(uid):
                    return True
    gate = _get(context, "source_quality_gate", "source_quality",
                default=None)
    if gate is None and isinstance(state, Mapping):
        gate = state.get("source_quality_gate")
    for gate_name in ("blocked_indexes", "unconfirmed_indexes",
                      "blocked_segment_indexes", "source_unconfirmed_indexes"):
        gate_values = _get(gate, gate_name, default=None)
        if gate_values is None:
            continue
        if isinstance(gate_values, Mapping):
            if uid is not None and gate_values.get(str(uid)):
                return True
            if index is not None and (gate_values.get(index)
                                      or gate_values.get(str(index))):
                return True
            continue
        if isinstance(gate_values, Iterable) and not isinstance(
                gate_values, (str, bytes)):
            for item in gate_values:
                if item is True:
                    return True
                if index is not None and str(item) == str(index):
                    return True
                if uid is not None and str(item) == str(uid):
                    return True
    flags = _get(gate, "flags", "blocked", "items", default=None)
    if isinstance(flags, (list, tuple)):
        for flag in flags:
            if not isinstance(flag, Mapping):
                continue
            if flag.get("confirmed") or flag.get("resolved"):
                continue
            flag_index = _get(flag, "segment_index", "segment_id", "index",
                              default=None)
            flag_uid = _text(_get(flag, "segment_uid", "uid", default=""))
            if (index is not None and flag_index is not None
                    and str(flag_index) == str(index)) or (
                    uid is not None and flag_uid and flag_uid == str(uid)):
                return True
    return False


def _occurrence_lookup(context: Any, state: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    raw = None
    for obj in (context, state):
        raw = _get(obj, "occurrences", "book_bible_occurrences", default=None)
        if raw is not None:
            break
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            result[str(key)] = value
            occ_uid = _text(_get(value, "id", "occurrence_id", default=""))
            if occ_uid:
                result[occ_uid] = value
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for value in raw:
            occ_id = _text(_get(value, "id", "occurrence_id", default=""))
            if occ_id:
                result[occ_id] = value
    return result


def _source_texts_from(context: Any, state: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    for container in (context, state):
        for name in ("source_texts", "source_by_uid", "segments",
                     "source_segments"):
            raw = _get(container, name, default=None)
            if isinstance(raw, Mapping):
                for key, value in raw.items():
                    if isinstance(value, Mapping):
                        result[str(key)] = _text(
                            _get(value, "source", "text", default=""))
                    else:
                        result[str(key)] = _text(value)
                return result
    return result


def _row_evidence_conflict(row: Mapping[str, Any], context: Any,
                           state: Any, pair: Mapping[str, Any],
                           uid: Any, index: Any,
                           occurrence_map: dict[str, Any],
                           source_texts: dict[str, str]) -> Optional[tuple[str, str]]:
    # Explicit flags.
    status = _norm(_get(row, "occurrence_status", "occ_status", "evidence_status",
                        "evidence_state", default=""))
    if status:
        if status in {"proposed", "needs_review", "unconfirmed", "pending_confirm"}:
            return "needs_review", "出现记录尚未确认，待人工复核。"
        if status in {"stale", "missing", "invalid", "expired"}:
            return "stale_occurrence", _REASON_DETAILS["stale_occurrence"]
        if status in {"changed", "updated", "mismatch"}:
            return "evidence_changed", _REASON_DETAILS["evidence_changed"]
    if _get(row, "stale_occurrence", "occurrence_stale", default=None) is True \
            or _get(row, "occurrence_valid", default=None) is False:
        return "stale_occurrence", _REASON_DETAILS["stale_occurrence"]
    if _get(row, "evidence_changed", "evidence_stale", default=None) is True \
            or _get(row, "evidence_valid", default=None) is False:
        return "evidence_changed", _REASON_DETAILS["evidence_changed"]
    if _get(row, "quote_matches", "quote_verified", default=None) is False:
        return "evidence_changed", _REASON_DETAILS["evidence_changed"]
    if _get(row, "rule_changed", "rules_changed", "rule_invalid",
            default=None) is True:
        return "rules_changed", _REASON_DETAILS["rules_changed"]
    if _get(row, "decision_changed", "decision_valid",
            default=None) is False or _get(row, "decision_changed",
                                           default=None) is True:
        return "decision_changed", _REASON_DETAILS["decision_changed"]

    # Row-level metadata mismatch against live context.
    ok, _category = _meta_matches(row, context, _EVIDENCE_META_KEYS)
    if not ok:
        return "evidence_changed", _REASON_DETAILS["evidence_changed"]
    ok, _category = _meta_matches(row, context, _RULE_META_KEYS)
    if not ok:
        return "rules_changed", _REASON_DETAILS["rules_changed"]

    # Explicit live occurrence record lookup.
    occ_id = _text(_get(row, "occurrence_id", "occ_id", default=""))
    occurrence = occurrence_map.get(occ_id) if occ_id else None
    if occurrence is not None:
        occ_status = _norm(_get(occurrence, "status", default=""))
        if occ_status and occ_status not in {"confirmed", "resolved"}:
            if occ_status in {"proposed", "needs_review"}:
                return "needs_review", "出现记录尚未确认，待人工复核。"
            return "stale_occurrence", _REASON_DETAILS["stale_occurrence"]
        actual_surface = _text(_get(occurrence, "surface", "quote",
                                    default=""))
        row_surface = _text(_get(row, "surface", "quote", default=""))
        if actual_surface and row_surface and actual_surface != row_surface:
            return "evidence_changed", "出现记录引文已变化，跳过。"
        for field in ("start", "end"):
            actual = _get(occurrence, field, default=None)
            expected = _get(row, field, default=None)
            if actual is not None and expected is not None \
                    and str(actual) != str(expected):
                return "stale_occurrence", "出现记录位置已过期，跳过。"

    # Revalidate the source span against the live source text when available.
    start = _get(row, "start", "source_start", default=None)
    end = _get(row, "end", "source_end", default=None)
    surface = _text(_get(row, "surface", "quote", default=""))
    source_key = str(uid) if uid is not None else str(index)
    source_text = source_texts.get(source_key)
    if source_text and isinstance(start, int) and isinstance(end, int) \
            and not isinstance(start, bool) and not isinstance(end, bool):
        if not (0 <= start < end <= len(source_text)):
            return "stale_occurrence", _REASON_DETAILS["stale_occurrence"]
        if surface and source_text[start:end] != surface:
            return "stale_occurrence", _REASON_DETAILS["stale_occurrence"]

    # Optional expected decision supplied by the live context/caller.
    resolver = _get(context, "resolve_decision", "decision_resolver",
                    default=None)
    if callable(resolver):
        try:
            resolved = resolver(row, pair)
        except Exception:  # noqa: BLE001 - a resolver failure is not evidence of safety
            return "decision_changed", _REASON_DETAILS["decision_changed"]
        if resolved is not None:
            if isinstance(resolved, Mapping):
                expected = _text(_get(resolved, "new_decision", "rendering",
                                      "after", "decision", default=""))
            else:
                expected = _text(resolved)
            actual = _text(_get(row, "new_decision", "after", "candidate_target",
                                "rendering", default=""))
            if expected and actual and expected != actual:
                return "decision_changed", _REASON_DETAILS["decision_changed"]
            if not expected and actual:
                return "decision_changed", _REASON_DETAILS["decision_changed"]
    decisions = _get(context, "decisions", "expected_decisions",
                     "live_decisions", default=None)
    if isinstance(decisions, Mapping):
        key = occ_id or str(uid) or str(index)
        expected = decisions.get(key)
        if expected is None and uid is not None:
            expected = decisions.get(str(uid))
        if expected is None and index is not None:
            expected = decisions.get(index)
        if expected is not None:
            if isinstance(expected, Mapping):
                expected_text = _text(_get(expected, "new_decision", "rendering",
                                           "after", "decision", default=""))
            else:
                expected_text = _text(expected)
            actual = _text(_get(row, "new_decision", "after", "rendering",
                                "candidate_target", default=""))
            if expected_text and actual and expected_text != actual:
                return "decision_changed", _REASON_DETAILS["decision_changed"]
    return None


def _row_alignment_conflict(row: Mapping[str, Any],
                            target: str) -> Optional[tuple[str, str]]:
    # Explicit category / lifecycle markers.
    category = _norm(_get(row, "category", "row_kind", default=""))
    if category in {"protected"} or _get(row, "protected", default=None) is True:
        return "protected", "段落受人工保护，跳过。"
    if category in {"exception"} or _get(row, "exception", default=None) is True:
        return "name_exception", _REASON_DETAILS["name_exception"]
    if category in {"needs_review"} or _get(row, "needs_review",
                                            default=None) is True:
        return "needs_review", _REASON_DETAILS["needs_review"]
    if category in {"already_ok"} or _get(row, "already_ok",
                                          default=None) is True:
        return "already_ok", _REASON_DETAILS["already_ok"]
    if category in {"changed"}:
        return "translation_changed", _REASON_DETAILS["translation_changed"]
    if _get(row, "verification_failed", "verify_failed",
            default=None) is True:
        return "verification_failed", _REASON_DETAILS["verification_failed"]
    if _get(row, "cannot_align", default=None) is True:
        return "cannot_align", _REASON_DETAILS["cannot_align"]

    before = _row_before(row)
    if before is not None and before != target:
        return "target_changed", _REASON_DETAILS["target_changed"]

    edits_raw = _get(row, "edits", "replacements", default=None)
    edits: list[tuple[int, int, str, str]] = []
    if isinstance(edits_raw, Sequence) and not isinstance(edits_raw, (str, bytes)):
        for edit in edits_raw:
            if isinstance(edit, Mapping):
                start = _get(edit, "target_start", "start", default=None)
                end = _get(edit, "target_end", "end", default=None)
                old = _text(_get(edit, "old_text", "old", "before", default=""))
                new = _text(_get(edit, "new_text", "new", "after", default=""))
            else:
                start = _get(edit, "target_start", "start", default=None)
                end = _get(edit, "target_end", "end", default=None)
                old = _text(_get(edit, "old_text", "old", "before", default=""))
                new = _text(_get(edit, "new_text", "new", "after", default=""))
            if not isinstance(start, int) or not isinstance(end, int) \
                    or isinstance(start, bool) or isinstance(end, bool):
                return "cannot_align", _REASON_DETAILS["cannot_align"]
            if not (0 <= start < end <= len(target)):
                return "cannot_align", _REASON_DETAILS["cannot_align"]
            if old and target[start:end] != old:
                return "translation_changed", _REASON_DETAILS["translation_changed"]
            edits.append((start, end, old, new))
    if edits:
        ordered = sorted(edits, key=lambda item: (item[0], item[1]))
        last_end = -1
        for start, end, _old, _new in ordered:
            if start < last_end:
                return "overlap", _REASON_DETAILS["overlap"]
            last_end = end
        after = _row_after(row)
        if after is not None:
            rebuilt = target
            for start, end, _old, new in reversed(ordered):
                rebuilt = rebuilt[:start] + new + rebuilt[end:]
            if rebuilt != after:
                return "preview_mismatch", _REASON_DETAILS["preview_mismatch"]
    spans_raw = _get(row, "target_spans", default=None)
    if isinstance(spans_raw, Sequence) and not isinstance(spans_raw, (str, bytes)):
        spans: list[tuple[int, int]] = []
        for span in spans_raw:
            if isinstance(span, Mapping):
                start = _get(span, "start", "target_start", default=None)
                end = _get(span, "end", "target_end", default=None)
            elif isinstance(span, (list, tuple)) and len(span) >= 2:
                start, end = span[0], span[1]
            else:
                continue
            if not isinstance(start, int) or not isinstance(end, int) \
                    or isinstance(start, bool) or isinstance(end, bool) \
                    or not (0 <= start < end <= len(target)):
                return "cannot_align", _REASON_DETAILS["cannot_align"]
            spans.append((start, end))
        spans.sort()
        for left, right in zip(spans, spans[1:]):
            if right[0] < left[1]:
                return "overlap", _REASON_DETAILS["overlap"]
    return None


def _protection_for_row(row: Mapping[str, Any], pair: Mapping[str, Any],
                        context: Any, state: Any, uid: Any, index: Any
                        ) -> tuple[str, ...]:
    drafts = _drafts_from(context, state)
    pending = _pending_from(context, state)
    extra = _get(context, "extra_protection", "protection_marks",
                 "protection", default=None)
    if isinstance(extra, Mapping):
        extra = _get(extra, "marks", "reasons", "protection", default=None)
    uid_arg = uid if uid not in (None, "") else _get(
        pair, "segment_uid", "uid", default=None)
    state_arg = state if isinstance(state, Mapping) else None
    return _guard.protection_marks(
        row, pair, drafts=drafts, pending_candidates=pending,
        state=state_arg, uid=uid_arg, index=index, extra=extra)


def _selected_indexes(rows: list[Any], preview: Any, context: Any
                      ) -> Optional[set[int]]:
    selection = _get(context, "selected", "selected_rows", "selection",
                     "selected_indexes", "selected_uids", "select",
                     default=None)
    if selection is None:
        selection = _get(preview, "selected", "selected_rows", "selection",
                         "selected_indexes", "selected_uids", "select",
                         default=None)
    if selection is None:
        return None
    if isinstance(selection, Mapping):
        selected = [key for key, value in selection.items() if value]
    elif isinstance(selection, (str, bytes)):
        selected = [selection]
    elif isinstance(selection, Iterable):
        selected = list(selection)
    else:
        selected = [selection]
    wanted_positions: set[int] = set()
    wanted_tokens: set[str] = set()
    for item in selected:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            if 0 <= item < len(rows):
                wanted_positions.add(item)
            else:
                wanted_tokens.add(str(item))
        else:
            text = _text(item)
            if text:
                wanted_tokens.add(text)
    if not wanted_positions and not wanted_tokens:
        return set()
    result: set[int] = set()
    for position, row in enumerate(rows):
        row_map = _row_dict(row)
        row_uid = _text(_get(row_map, "segment_uid", "uid", "expected_uid",
                             default=""))
        row_index = _get(row_map, "segment_index", "index", default=None)
        tokens = {row_uid,
                  "" if row_index is None else str(row_index)}
        tokens.update(_row_finding_ids(row_map))
        if position in wanted_positions:
            result.add(position)
        elif any(text in wanted_tokens for text in tokens if text):
            result.add(position)
    return result

def _row_sort_key(row: Any, position: int) -> tuple:
    index = _get(row, "segment_index", "index", default=None)
    uid = _text(_get(row, "segment_uid", "uid", default=""))
    start = _get(row, "start", "source_start", default=None)
    end = _get(row, "end", "source_end", default=None)
    if start is None and isinstance(_get(row, "target_span", default=None),
                                    (list, tuple)):
        start = _get(row, "target_span")[0]
    if end is None and isinstance(_get(row, "target_span", default=None),
                                  (list, tuple)):
        end = _get(row, "target_span")[1]
    occurrence = _get(row, "occurrence_index", default=None)
    def numeric(value: Any) -> int:
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else 10**9
    return (numeric(index), uid, numeric(start), numeric(end),
            numeric(occurrence), position)


def _result_row(original: Any, *, status: str, allowed: bool,
                reason: str = "", detail: str = "",
                protection: Sequence[str] = (),
                finding_ids: Optional[Sequence[str]] = None,
                selected: bool = True, **extra: Any) -> dict[str, Any]:
    row = dict(original) if isinstance(original, Mapping) else {}
    if finding_ids is not None:
        row["finding_ids"] = list(finding_ids)
    row.update({
        "status": status,
        "allowed": bool(allowed),
        "selected": bool(selected),
        "reason": reason,
        "detail": detail or _REASON_DETAILS.get(reason, ""),
        "protection": list(protection),
        "codes": [reason] if reason else [],
    })
    row.setdefault("finding_ids", [])
    row["issue_ids"] = list(row.get("finding_ids") or [])
    row.update(extra)
    return row


def _detail_for(reason: str, fallback: str = "") -> str:
    return fallback or _REASON_DETAILS.get(reason, "")


def _rejected_plan(rows: list[Any], unselected: list[Any], *, tier: str,
                   reason: str, detail: str, preview_id: str,
                   selected_positions: Optional[set[int]],
                   decision=None) -> PreviewPlan:
    skipped: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    for position, row in enumerate(rows):
        ids = _row_finding_ids(row)
        is_selected = selected_positions is None or position in selected_positions
        if not is_selected:
            result = _result_row(row, status="unselected", allowed=False,
                                 reason="not_selected",
                                 detail=_REASON_DETAILS["not_selected"],
                                 finding_ids=ids, selected=False)
            unselected.append(result)
            all_rows.append(result)
            continue
        result = _result_row(row, status="rejected", allowed=False,
                             reason=reason, detail=detail,
                             finding_ids=ids, selected=True)
        skipped.append(result)
        all_rows.append(result)
    plan = PreviewPlan({
        "preview_id": preview_id,
        "status": "rejected",
        "allowed": False,
        "authorized": bool(decision.allowed) if decision is not None else False,
        "ok": False,
        "tier": tier,
        "impact": tier,
        "impact_tier": tier,
        "requires_preview": _guard.tier_requires_preview(tier),
        "requires_confirmation": _guard.tier_requires_confirmation(tier),
        "reason": reason,
        "detail": detail,
        "codes": [reason],
        "rows": [],
        "applied": [],
        "allowed_rows": [],
        "applicable": [],
        "planned": [],
        "accepted": [],
        "groups": [],
        "skipped": skipped,
        "unselected": unselected,
        "all_rows": all_rows,
        "row_results": all_rows,
        "checked_rows": all_rows,
        "finding_ids": [],
        "changed_indexes": [],
    })
    if decision is not None:
        plan["decision"] = decision
        plan["decision_dict"] = decision.to_dict()
    return plan


def _preview_id(preview: Any, context: Any) -> str:
    explicit = _text(_get(preview, "preview_id", "id", default=""))
    if explicit:
        return explicit
    return "rp-" + hashlib.sha1(
        _stable([_get(preview, key, default=None) for key in (
            "rule_fingerprint", "rules_fingerprint", "rule_version",
            "evidence_fingerprint", "evidence_version", "tier")]).encode(
                "utf-8")).hexdigest()[:12]


def revalidate_preview_rows(preview: Any, context: Any = None) -> PreviewPlan:
    """Revalidate preview rows against a pure in-memory context snapshot."""
    context = context if context is not None else {}
    if not isinstance(context, Mapping) and not hasattr(context, "__dict__"):
        context = {}
    rows = [_row_dict(row) for row in _preview_rows(preview, context)]
    diffs = _preview_diffs(preview)
    selected_positions = _selected_indexes(rows, preview, context)
    pairs, state = _context_pairs(context)
    occurrence_map = _occurrence_lookup(context, state)
    source_texts = _source_texts_from(context, state)
    preview_id = _preview_id(preview, context)

    # RipplePreview input: enrich applicable occurrence rows with diff text.
    if diffs and rows and not isinstance(preview, Mapping):
        enriched = []
        for row in rows:
            uid = _text(_get(row, "segment_uid", "uid", default=""))
            diff = diffs.get(uid)
            if diff is None:
                enriched.append(row)
                continue
            row_map = dict(row)
            row_map.setdefault("before", _get(diff, "before", default=""))
            row_map.setdefault("after", _get(diff, "after", default=""))
            if _get(diff, "edits", default=None) is not None:
                row_map.setdefault("edits", _get(diff, "edits"))
            enriched.append(row_map)
        rows = enriched

    explicit_tier = _get(preview, "tier", "impact", "impact_tier", default=None)
    if explicit_tier is None:
        explicit_tier = _get(context, "tier", "impact", "impact_tier",
                             default=None)
    computed_tier = _guard.assess_impact(
        rows, chapters=_get(context, "chapters", default=None),
        document_profile=_get(context, "document_profile",
                              "profile", default=None),
        state=state if isinstance(state, Mapping) else None,
        tier=explicit_tier).tier
    if explicit_tier is not None and rows:
        computed_auto = _guard.assess_impact(
            rows, chapters=_get(context, "chapters", default=None),
            document_profile=_get(context, "document_profile",
                                  "profile", default=None),
            state=state if isinstance(state, Mapping) else None).tier
        rank = {_guard.TIER_SEGMENT: 0, _guard.TIER_CHAPTER: 1,
                _guard.TIER_BOOK: 2}
        if rank.get(computed_auto, 0) > rank.get(computed_tier, 0):
            computed_tier = computed_auto
    tier = computed_tier

    # Global rule / evidence / approval fingerprints: mismatch rejects batch.
    rules_ok, _rule_category = _meta_matches(preview, context, _RULE_META_KEYS)
    if rules_ok and isinstance(state, Mapping):
        rules_ok, _rule_category = _meta_matches(preview, state, _RULE_META_KEYS)
    if not rules_ok:
        return _rejected_plan(
            rows, [], tier=tier, reason="rules_changed",
            detail=_REASON_DETAILS["rules_changed"], preview_id=preview_id,
            selected_positions=selected_positions)
    evidence_ok, _ev_category = _meta_matches(
        preview, context, _EVIDENCE_META_KEYS)
    if evidence_ok and isinstance(state, Mapping):
        evidence_ok, _ev_category = _meta_matches(
            preview, state, _EVIDENCE_META_KEYS)
    if not evidence_ok:
        return _rejected_plan(
            rows, [], tier=tier, reason="evidence_changed",
            detail=_REASON_DETAILS["evidence_changed"], preview_id=preview_id,
            selected_positions=selected_positions)

    # Authorization: model restriction + whole-book preview confirmation.
    preview_for_auth = _get(context, "approved_preview", "confirmed_preview",
                            default=None) or preview
    confirmed = bool(_get(context, "confirmed", "preview_confirmed",
                          default=False))
    live_preview = _get(context, "live_preview", "current_preview",
                        "live", default=None)
    decision = _guard.authorize_change(
        tier=tier, preview=preview_for_auth, confirmed=confirmed,
        preview_confirmed=_get(context, "preview_confirmed", default=None),
        live_preview=live_preview,
        actor=_get(context, "actor", default=""),
        actor_type=_get(context, "actor_type", default=""),
        operation=_get(context, "operation", default=""),
        state=state if isinstance(state, Mapping) else None,
        chapters=_get(context, "chapters", default=None),
        document_profile=_get(context, "document_profile", "profile",
                              default=None))
    authorization_denied = not decision.allowed

    # Validate selected rows in deterministic order.  Row-level conflicts are
    # still evaluated when authorization is denied so protection reasons stay
    # observable; otherwise-valid rows are rejected with the authorization
    # reason below and never reported as applied.
    ordered: list[tuple[int, Any]] = sorted(
        enumerate(rows), key=lambda item: _row_sort_key(item[1], item[0]))
    skipped: list[dict[str, Any]] = []
    unselected: list[dict[str, Any]] = []
    selected_results: list[dict[str, Any]] = []
    all_results_by_pos: dict[int, dict[str, Any]] = {}

    for position, row in ordered:
        row_map = row if isinstance(row, Mapping) else {}
        ids = _row_finding_ids(row)
        is_selected = (selected_positions is None
                       or position in selected_positions)
        if not is_selected:
            result = _result_row(row, status="unselected", allowed=False,
                                 reason="not_selected",
                                 detail=_REASON_DETAILS["not_selected"],
                                 finding_ids=ids, selected=False)
            unselected.append(result)
            all_results_by_pos[position] = result
            continue

        uid = _get(row_map, "segment_uid", "uid", "expected_uid", default=None)
        index = _get(row_map, "segment_index", "index", default=None)
        pair, actual_uid = _pair_lookup(pairs, uid, index)
        if pair is None:
            pair = _get(row_map, "pair", "current_pair", default=None)
            if isinstance(pair, Mapping):
                pair = dict(pair)
                actual_uid = actual_uid or _text(
                    _get(pair, "segment_uid", "uid", default=""))
            else:
                pair = None
        if pair is None:
            result = _result_row(row, status="skipped", allowed=False,
                                 reason="segment_missing",
                                 detail=_REASON_DETAILS["segment_missing"],
                                 finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        expected_uid = _text(uid)
        actual_uid_text = _text(actual_uid)
        if expected_uid and actual_uid_text and expected_uid != actual_uid_text:
            result = _result_row(row, status="skipped", allowed=False,
                                 reason="segment_uid_mismatch",
                                 detail=_REASON_DETAILS["segment_uid_mismatch"],
                                 finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        marks = _protection_for_row(row_map, pair, context,
                                    state if isinstance(state, Mapping) else {},
                                    uid, index)
        if marks:
            result = _result_row(
                row, status="skipped", allowed=False,
                reason=_guard.skip_reason(marks),
                detail=_guard.skip_detail(marks),
                protection=marks, finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        if _source_quality_blocked(context, state if isinstance(state, Mapping)
                                   else {}, row_map, pair, uid, index):
            result = _result_row(row, status="skipped", allowed=False,
                                 reason="source_unconfirmed",
                                 detail=_REASON_DETAILS["source_unconfirmed"],
                                 finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        current_signature = _pair_signature(pair)
        diff, _subreason, diff_detail = _baseline_diff(
            _row_baseline(row_map), current_signature)
        if diff:
            result = _result_row(row, status="skipped", allowed=False,
                                 reason="baseline_changed",
                                 detail=diff_detail or _detail_for(
                                     "baseline_changed"),
                                 finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        target = str(pair.get("target") or "")
        alignment = _row_alignment_conflict(row_map, target)
        if alignment is not None:
            align_reason, align_detail = alignment
            result = _result_row(row, status="skipped", allowed=False,
                                 reason=align_reason, detail=align_detail,
                                 finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        evidence_conflict = _row_evidence_conflict(
            row_map, context, state if isinstance(state, Mapping) else {},
            pair, uid, index, occurrence_map, source_texts)
        if evidence_conflict is not None:
            ev_reason, ev_detail = evidence_conflict
            result = _result_row(row, status="skipped", allowed=False,
                                 reason=ev_reason, detail=ev_detail,
                                 finding_ids=ids)
            skipped.append(result)
            all_results_by_pos[position] = result
            continue

        result = _result_row(row, status="allowed", allowed=True,
                             finding_ids=ids, baseline=current_signature)
        selected_results.append(result)
        all_results_by_pos[position] = result

    # Aggregate allowed rows by segment + translation baseline, keeping all
    # finding/issue IDs.  Reuse guard.aggregate_issues for the ID union.
    pseudo_findings: list[dict[str, Any]] = []
    group_rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
    group_order: list[tuple[str, str]] = []
    group_baseline: dict[tuple[str, str], dict[str, Any]] = {}
    for result in selected_results:
        uid = _text(result.get("segment_uid", result.get("uid", "")))
        index = result.get("segment_index", result.get("index"))
        baseline = result.get("baseline") or {}
        baseline_key = _stable(baseline)
        key = (uid if uid else f"#{index}", baseline_key)
        if key not in group_rows:
            group_rows[key] = []
            group_order.append(key)
            group_baseline[key] = baseline
        group_rows[key].append(result)
        for finding_id in result.get("finding_ids") or []:
            pseudo_findings.append({
                "finding_id": finding_id,
                "segment_uid": uid,
                "segment_index": index,
                "baseline": baseline,
            })
    id_unions: dict[tuple[str, str], list[str]] = {}
    if pseudo_findings:
        for group in _guard.aggregate_issues(
                pseudo_findings, state=state if isinstance(state, Mapping)
                else None):
            g_uid = _text(group.get("segment_uid") or "")
            g_index = group.get("segment_index")
            g_key = (g_uid if g_uid else f"#{g_index}",
                     group.get("baseline_key") or "")
            id_unions[g_key] = list(group.get("finding_ids") or [])
    applied: list[dict[str, Any]] = []
    for key in sorted(group_order, key=lambda item: min(
            _row_sort_key(row, 0) for row in group_rows[item])):
        members = group_rows[key]
        first = dict(members[0])
        ids = list(id_unions.get(key) or [])
        if not ids:
            seen: set[str] = set()
            for member in members:
                for finding_id in member.get("finding_ids") or []:
                    if finding_id not in seen:
                        seen.add(finding_id)
                        ids.append(finding_id)
        first["finding_ids"] = ids
        first["issue_ids"] = list(ids)
        first["rows"] = list(members)
        first["occurrences"] = len(members)
        first["count"] = len(members)
        first["status"] = "allowed"
        first["allowed"] = True
        first["selected"] = True
        first["protection"] = []
        first["reason"] = ""
        first["detail"] = ""
        first["codes"] = []
        first["baseline"] = group_baseline.get(key) or first.get("baseline")
        applied.append(first)

    # Merge optional explicit draft-like rows when callers pass preview drafts.
    # (Guard merge_drafts is reused for duplicate ID union only; no I/O.)
    applied = sorted(applied, key=lambda row: _row_sort_key(row, 0))
    valid_before_authorization = list(applied)
    if authorization_denied:
        auth_reason = decision.code or "rejected"
        auth_detail = decision.reason or _detail_for(auth_reason)
        for result in selected_results:
            rejected = dict(result)
            rejected.update({
                "status": "rejected",
                "allowed": False,
                "reason": auth_reason,
                "detail": auth_detail,
                "codes": [auth_reason],
            })
            skipped.append(rejected)
        applied = []
    skipped = sorted(skipped, key=lambda row: _row_sort_key(row, 0))
    unselected = sorted(unselected, key=lambda row: _row_sort_key(row, 0))
    all_rows = sorted(
        (all_results_by_pos[pos] for pos in sorted(all_results_by_pos)),
        key=lambda row: _row_sort_key(row, 0))
    finding_ids: list[str] = []
    for row in applied:
        for finding_id in row.get("finding_ids") or []:
            if finding_id not in finding_ids:
                finding_ids.append(finding_id)
    changed_indexes = sorted({
        int(row.get("segment_index", row.get("index")))
        for row in applied
        if isinstance(row.get("segment_index", row.get("index")), int)
        and not isinstance(row.get("segment_index", row.get("index")), bool)
    })
    if authorization_denied:
        status = "rejected"
    elif not rows:
        status = "nothing_applicable"
    elif not applied and skipped:
        status = "nothing_applicable"
    elif applied:
        status = "planned"
    else:
        status = "nothing_selected"
    plan = PreviewPlan({
        "preview_id": preview_id,
        "status": status,
        "allowed": bool(decision.allowed),
        "authorized": bool(decision.allowed),
        "ok": bool(applied),
        "tier": tier,
        "impact": tier,
        "impact_tier": tier,
        "requires_preview": _guard.tier_requires_preview(tier),
        "requires_confirmation": _guard.tier_requires_confirmation(tier),
        "reason": "" if decision.allowed else (decision.code or "rejected"),
        "detail": "" if decision.allowed else (
            decision.reason or _detail_for(decision.code)),
        "codes": [] if decision.allowed else [decision.code or "rejected"],
        "rows": applied,
        "applied": applied,
        "allowed_rows": applied,
        "applicable": applied,
        "planned": applied,
        "accepted": applied,
        "groups": applied,
        "would_apply": valid_before_authorization,
        "product_rows": applied,
        "skipped": skipped,
        "rejected": skipped,
        "unselected": unselected,
        "all_rows": all_rows,
        "row_results": all_rows,
        "checked_rows": all_rows,
        "finding_ids": finding_ids if not authorization_denied else [],
        "changed_indexes": changed_indexes if not authorization_denied else [],
        "decision": decision,
        "decision_dict": decision.to_dict(),
    })
    return plan


def plan_preview_rows(preview: Any, context: Any = None) -> PreviewPlan:
    return revalidate_preview_rows(preview, context)


def classify_preview_tier(preview: Any, context: Any = None) -> str:
    return revalidate_preview_rows(preview, context).get("tier", _guard.TIER_SEGMENT)
