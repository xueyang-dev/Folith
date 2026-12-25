"""概念级术语决策卡片：一个概念（一组 surface 变体 + 竞争译法）一张卡。

Issue #96。设计见 docs/issue-96-concept-decision-cards.md：

- **卡片构建是只读建议**：`build_concept_cards` 汇集 #95 聚类与 registry
  observations，永不写状态；唯一写路径是显式的人工决策。
- **决策持久化在 ``state["concept_decisions"]``**：文档级首选译名 +
  segment/section 级例外 + keep_variants（文字游戏/多义/各自符合语境）。
- **继承按 member_keys 交集匹配**，不依赖 card_id 精确命中——概念后来长出
  新变体时老决策仍生效，不会出现第二张矛盾卡。
- **复用既有真相**：译法选项来自 `consistency.current_occurrences`（逐段
  实际用法），写回走 `EntityRegistry.lock`；不建立平行数据。零模型调用。
"""
from __future__ import annotations

import datetime
import hashlib
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import consistency
from . import terminology_variants as tv

__all__ = [
    "normalize_concept_decisions",
    "card_id",
    "build_concept_cards",
    "decision_for_keys",
    "decision_for_form",
    "record_concept_decision",
    "split_concept_card",
    "contextual_segment_checks",
]


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _clean(value: Any, limit: int = 300) -> str:
    return str(value or "").strip()[:limit].rstrip()


def _casefold(value: Any) -> str:
    return tv.casefold_key(value)


_UNSET = object()

# #976 分译条件的保存上限；超限拒绝保存，不静默截断。
MAX_CONTEXTUAL_TARGETS = 6
MAX_REJECTED_ALTERNATIVES = 20
MAX_CONTEXT_CUES = 8
MAX_CUE_CHARS = 80
MAX_EVIDENCE_ANCHORS = 8
MAX_EVIDENCE_ANCHOR_CHARS = 200


def _strip_text(value: Any) -> str:
    return str(value or "").strip()


def _normalize_nonempty_strings(value: Any) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    result: List[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text:
            result.append(text)
    return result


def _normalize_evidence_anchors(value: Any) -> List[str]:
    return _normalize_nonempty_strings(value)


def _normalize_evidence_segments(value: Any) -> List[int]:
    if not isinstance(value, (list, tuple)):
        return []
    result: List[int] = []
    for item in value:
        if isinstance(item, bool):
            continue
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number >= 0:
            result.append(number)
    return result


def _normalize_contextual_variants(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        return []
    variants: List[Dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        target = _strip_text(item.get("target"))
        if not target:
            continue
        cues = item.get("context_cues")
        if isinstance(cues, str):
            cues = [cues]
        if not isinstance(cues, (list, tuple)):
            cues = []
        clean_cues = []
        for cue in cues:
            if not isinstance(cue, str):
                continue
            text = cue.strip()
            if text:
                clean_cues.append(text)
        variants.append({
            "target": target,
            "context_cues": clean_cues,
            "sense_label": _strip_text(item.get("sense_label")),
            "rationale": _strip_text(item.get("rationale")),
            "evidence_segments": _normalize_evidence_segments(
                item.get("evidence_segments")),
        })
    return variants


def _normalize_rejected_alternatives(value: Any) -> List[Dict[str, str]]:
    if not isinstance(value, (list, tuple)):
        return []
    alternatives: List[Dict[str, str]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        target = _strip_text(item.get("target"))
        if not target:
            continue
        alternatives.append({
            "target": target,
            "reason": _strip_text(item.get("reason")),
        })
    return alternatives


def _validate_contextual_limits(variants: Sequence[Mapping[str, Any]],
                                rejected: Sequence[Mapping[str, Any]],
                                anchors: Sequence[str] = ()) -> None:
    if len(variants) > MAX_CONTEXTUAL_TARGETS:
        raise ValueError(
            f"每个概念最多保存 {MAX_CONTEXTUAL_TARGETS} 个分译译名；"
            "当前超出上限，未保存。")
    if len(rejected) > MAX_REJECTED_ALTERNATIVES:
        raise ValueError(
            f"每个概念最多保存 {MAX_REJECTED_ALTERNATIVES} 个排除译名；"
            "当前超出上限，未保存。")
    for variant in variants:
        cues = list(variant.get("context_cues") or [])
        if len(cues) > MAX_CONTEXT_CUES:
            raise ValueError(
                f"每个译名最多保存 {MAX_CONTEXT_CUES} 条语境线索；"
                "当前超出上限，未保存。")
        for cue in cues:
            if len(str(cue)) > MAX_CUE_CHARS:
                raise ValueError(
                    f"每条语境线索最多 {MAX_CUE_CHARS} 个字符；"
                    "当前超出上限，未保存。")
    if len(anchors) > MAX_EVIDENCE_ANCHORS:
        raise ValueError(
            f"每个概念最多保存 {MAX_EVIDENCE_ANCHORS} 条证据引文；"
            "当前超出上限，未保存。")
    for anchor in anchors:
        if len(str(anchor)) > MAX_EVIDENCE_ANCHOR_CHARS:
            raise ValueError(
                f"每条证据引文最多 {MAX_EVIDENCE_ANCHOR_CHARS} 个字符；"
                "当前超出上限，未保存。")


# ---------------- 决策结构 ----------------

_EMPTY: Dict[str, Any] = {
    "version": 1,
    "disabled": False,
    "cards": {},
    "manual_splits": [],
    "log": [],
}


def normalize_concept_decisions(raw: Any) -> Dict[str, Any]:
    """归一化概念决策结构；垃圾输入落到安全默认，绝不抛异常。"""
    decisions = {
        "version": 1,
        "disabled": False,
        "cards": {},
        "manual_splits": [],
        "log": [],
    }
    if not isinstance(raw, dict):
        return decisions
    decisions["disabled"] = bool(raw.get("disabled"))
    for pair in raw.get("manual_splits") or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        left, right = _casefold(pair[0]), _casefold(pair[1])
        if left and right and left != right:
            decisions["manual_splits"].append(sorted([left, right]))
    decisions["manual_splits"].sort()
    for key, entry in (raw.get("cards") or {}).items():
        if not isinstance(entry, dict):
            continue
        member_keys = sorted({_casefold(form) for form in entry.get("member_keys") or []
                              if _casefold(form)})
        if not member_keys:
            continue
        exceptions = []
        for exception in entry.get("exceptions") or []:
            if not isinstance(exception, dict):
                continue
            scope = _clean(exception.get("scope"), 80)
            target = _clean(exception.get("target"), 300)
            if not scope or not target or \
                    not (scope.startswith("segment:") or scope.startswith("section:")):
                continue
            exceptions.append({"scope": scope, "target": target,
                               "note": _clean(exception.get("note"), 240)})
        contextual_variants = _normalize_contextual_variants(
            entry.get("contextual_variants"))
        preferred_target = _clean(entry.get("preferred_target"))
        keep_variants = bool(entry.get("keep_variants"))
        if contextual_variants:
            keep_variants = True
            preferred_target = ""
        card = {
            "member_keys": member_keys,
            "preferred_target": preferred_target,
            "keep_variants": keep_variants,
            "exceptions": exceptions,
            "decided_at": _clean(entry.get("decided_at"), 40),
            "note": _clean(entry.get("note"), 240),
        }
        if "contextual_variants" in entry:
            card["contextual_variants"] = contextual_variants
        if "rejected_alternatives" in entry:
            card["rejected_alternatives"] = _normalize_rejected_alternatives(
                entry.get("rejected_alternatives"))
        if "related_terms" in entry:
            card["related_terms"] = _normalize_nonempty_strings(
                entry.get("related_terms"))
        if "scope_note" in entry:
            card["scope_note"] = _strip_text(entry.get("scope_note"))
        if "evidence_anchors" in entry:
            card["evidence_anchors"] = _normalize_evidence_anchors(
                entry.get("evidence_anchors"))
        if "status" in entry:
            card["status"] = _strip_text(entry.get("status"))
        if isinstance(entry.get("adopted_from"), dict):
            card["adopted_from"] = {str(k): _strip_text(v)
                                    for k, v in entry["adopted_from"].items()}
        decisions["cards"][str(key)] = card
    for entry in raw.get("log") or []:
        if isinstance(entry, dict):
            decisions["log"].append(dict(entry))
    return decisions


# 旧版本（0.9.1）归一化时会丢掉卡片里它不认识的字段，但保留未知的顶层键。
# 整份保存时另存一份顶层副本，读盘时补回；副本只用于恢复，不参与任何判断。
_BACKUP_KEY = "concept_decisions_backup"
_BACKUP_FIELDS = ("contextual_variants", "rejected_alternatives", "related_terms",
                  "scope_note", "evidence_anchors", "status", "adopted_from")


def _normalized_backup(backup: Any) -> List[Dict[str, Any]]:
    """副本按决策同一套规则归一化；读不懂的条目丢掉，绝不让任务打不开。"""
    cards = backup.get("cards") if isinstance(backup, dict) else None
    usable = {}
    for key, entry in (cards if isinstance(cards, dict) else {}).items():
        members = entry.get("member_keys") if isinstance(entry, dict) else None
        if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
            continue
        usable[key] = {name: entry[name]
                       for name in ("member_keys", "decided_at", *_BACKUP_FIELDS)
                       if name in entry}
    return list(normalize_concept_decisions({"cards": usable})["cards"].values())


def restore_decisions_from_backup(decisions: Dict[str, Any], backup: Any) -> Dict[str, Any]:
    """按 ``decided_at`` 补回旧版本丢掉的字段；旧版里做过的新决定保持原样。"""
    for copy in _normalized_backup(backup):
        if not copy["decided_at"]:
            continue
        members = set(copy["member_keys"])
        for card in decisions["cards"].values():
            # 旧版拆分卡片会换卡片 ID、成员变少，decided_at 不变。
            if card["decided_at"] != copy["decided_at"] \
                    or not set(card["member_keys"]) <= members:
                continue
            # 分译只在卡片仍是「保留变体」时补回。
            contextual_ok = card["keep_variants"] and not card["preferred_target"]
            for field in _BACKUP_FIELDS:
                if field in copy and field not in card \
                        and (field != "contextual_variants" or contextual_ok):
                    card[field] = copy[field]
    return decisions


def refresh_decisions_backup(state: Dict[str, Any]) -> None:
    """整份保存前按当前决策重建副本；没有新字段的任务不写这个键。"""
    decisions = state.get("concept_decisions")
    cards = decisions.get("cards") if isinstance(decisions, dict) else None
    saved = {}
    for key, card in (cards or {}).items():
        fields = {field: card[field] for field in _BACKUP_FIELDS if field in card}
        if fields:
            saved[key] = {"decided_at": card.get("decided_at", ""),
                          "member_keys": list(card.get("member_keys") or []), **fields}
    if saved:
        state[_BACKUP_KEY] = {"cards": saved}
    else:
        state.pop(_BACKUP_KEY, None)


def card_id(member_keys: Sequence[str]) -> str:
    """概念身份：member casefold 键集合的哈希。继承按键交集，不靠它精确命中。"""
    digest = hashlib.sha1()
    for key in sorted({_casefold(key) for key in member_keys if _casefold(key)}):
        digest.update(key.encode("utf-8"))
        digest.update(b"\x00")
    return "concept-" + digest.hexdigest()[:16]


def _stored_decision(decisions: Mapping[str, Any],
                     keys: Iterable[str]) -> tuple[Optional[str], Optional[Dict[str, Any]]]:
    probe = {_casefold(key) for key in keys or [] if _casefold(key)}
    if not probe:
        return None, None
    best, best_id, best_overlap = None, None, 0
    for entry_id, entry in (decisions.get("cards") or {}).items():
        if not isinstance(entry, Mapping):
            continue
        overlap = len(probe & set(entry.get("member_keys") or []))
        if overlap > best_overlap:
            best, best_id, best_overlap = entry, entry_id, overlap
    return best_id, (dict(best) if best is not None else None)


def decision_for_keys(state: Any, keys: Iterable[str]) -> Optional[Dict[str, Any]]:
    """按探测键与 member_keys 的交集查找已存决策（继承的核心入口）。"""
    decisions = normalize_concept_decisions(state)
    if decisions.get("disabled"):
        return None
    entry_id, best = _stored_decision(decisions, keys)
    if best is None:
        return None
    if not str(best.get("status") or "").strip():
        best["status"] = "confirmed"
    return {**best, "card_id": entry_id}


def decision_for_form(state: Any, form: str, *, segment_id: Any = None,
                      section_id: Any = None) -> Optional[Dict[str, Any]]:
    """任一 surface form（含后来出现的新变体）解析到它的概念决策。

    命中 ``segment:<id>`` / ``section:<id>`` 例外时返回例外译名
    （``exception=True``）；否则返回文档级决策。
    """
    hit = decision_for_keys(state, [_casefold(form), tv.punct_key(form)])
    if hit is None:
        return None
    wanted_scopes = []
    if segment_id is not None:
        wanted_scopes.append(f"segment:{segment_id}")
    if section_id not in (None, ""):
        wanted_scopes.append(f"section:{section_id}")
    for wanted in wanted_scopes:
        for exception in hit.get("exceptions") or []:
            if exception.get("scope") == wanted:
                return {**hit, "preferred_target": exception.get("target") or "",
                        "exception": True, "exception_scope": wanted,
                        "exception_note": exception.get("note") or ""}
    return {**hit, "exception": False}


# ---------------- 卡片构建（只读） ----------------

def _record_groups(records: List[Dict[str, Any]],
                   manual_splits: List[List[str]]) -> List[List[Dict[str, Any]]]:
    """把记录按 #95 聚类相连成概念组；无聚类的记录自成一组。"""
    by_id = {str(record.get("id")): record for record in records
             if str(record.get("id"))}
    members = tv.registry_members(SimpleNamespace(records=records))
    clusters = tv.build_candidate_clusters(
        members, {"manual_splits": manual_splits, "disabled": False})
    parent = {key: key for key in by_id}

    def _find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    tiers: Dict[tuple, str] = {}
    _TIER_RANK = {"exact": 0, "punctuation": 1, "morphological": 2}
    for cluster in clusters:
        ids = [str(m["record_id"]) for m in cluster["members"] if m.get("record_id")]
        for index in range(len(ids)):
            for other in ids[index + 1:]:
                _union(ids[index], other)
                tiers[tuple(sorted([ids[index], other]))] = cluster["tier"]
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for key, record in by_id.items():
        groups.setdefault(_find(key), []).append(record)
    output = []
    for group in groups.values():
        group_tier = None
        for (a, b), tier in tiers.items():
            if _find(a) == _find(b) and (group_tier is None
                                         or _TIER_RANK[tier] < _TIER_RANK[group_tier]):
                group_tier = tier
        group.sort(key=lambda record: str(record.get("id")))
        output.append((group, group_tier))
    output.sort(key=lambda item: str(item[0][0].get("id")))
    return output


def _options_for_group(group: List[Dict[str, Any]],
                       pairs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """聚合组内记录的逐段实际译法：每种译法一个选项（频次 = 涉及段数）。"""
    seen_rows: Dict[tuple, Dict[str, Any]] = {}
    for record in group:
        for row in consistency.current_occurrences(record, pairs):
            for variant in row.get("variants") or []:
                name = consistency.spelling(variant)
                if not name:
                    continue
                key = (int(row.get("index", -1)), consistency.spelling(name).casefold())
                seen_rows.setdefault(key, {"index": int(row.get("index", -1)),
                                           "variant": name,
                                           "source": row.get("source") or "",
                                           "target": row.get("target") or ""})
    by_variant: Dict[str, Dict[str, Any]] = {}
    for row in seen_rows.values():
        key = consistency.spelling(row["variant"]).casefold()
        option = by_variant.setdefault(key, {"target": row["variant"], "count": 0,
                                             "segment_indexes": [], "evidence": []})
        if row["index"] not in option["segment_indexes"]:
            option["segment_indexes"].append(row["index"])
        if len(option["evidence"]) < 6:
            option["evidence"].append({
                "segment_index": row["index"],
                "source": row["source"],
                "target": row["target"],
            })
    options = []
    for option in by_variant.values():
        option["count"] = len(option["segment_indexes"])
        option["segment_indexes"] = sorted(option["segment_indexes"])
        options.append(option)
    options.sort(key=lambda o: (-o["count"], o["target"].casefold()))
    return options


def build_concept_cards(records: Any, pairs: Any,
                        decisions: Any = None) -> List[Dict[str, Any]]:
    """构建概念卡（纯只读）：一个概念 = 相连的 surface 变体组 + 各译法选项。

    带已存决策的卡是 resolved 卡（``decision`` 非空）。``disabled`` 时返回空。
    """
    decisions = normalize_concept_decisions(decisions)
    if decisions.get("disabled"):
        return []
    from . import entity_registry as _entity_registry
    normalized = _entity_registry.normalize_registry(
        list(records) if isinstance(records, list) else [])
    try:
        pair_rows = [dict(pair) for pair in (pairs or []) if isinstance(pair, dict)]
    except (TypeError, ValueError):
        pair_rows = []
    cards = []
    for group, tier in _record_groups(normalized, decisions["manual_splits"]):
        options = _options_for_group(group, pair_rows)
        distinct = {consistency.spelling(o["target"]).casefold() for o in options}
        forms: List[str] = []
        keys: List[str] = []
        record_ids = []
        for record in group:
            record_ids.append(record.get("id"))
            for form in [record.get("source_form"), *(record.get("aliases") or [])]:
                name = consistency.spelling(form)
                if name and name not in forms:
                    forms.append(name)
                key = _casefold(name)
                if key and key not in keys:
                    keys.append(key)
        decision = decision_for_keys(decisions, keys)
        contextual = bool(
            isinstance(decision, Mapping) and decision.get("contextual_variants"))
        if len(group) < 2 and len(distinct) < 2 and not contextual:
            continue  # 单记录且译法唯一：没有需要决策的东西
        cards.append({
            "card_id": card_id(keys),
            "members": forms,
            "member_keys": sorted(keys),
            "record_ids": record_ids,
            "tier": tier,
            "confidence": ({"exact": "high", "punctuation": "medium",
                            "morphological": "low"}.get(tier)
                           if tier else None),
            "suggestion_only": tier == "morphological",
            "options": options,
            "affected_segments": sorted({index for option in options
                                         for index in option["segment_indexes"]}),
            "decision": decision,
        })
    cards.sort(key=lambda c: c["member_keys"][0])
    return cards




def contextual_segment_checks(decision: Any, pairs: Any, *,
                              indexes: Any = None) -> List[Dict[str, Any]]:
    """Read-only per-segment status checks when a card is opened in the UI."""
    from . import contextual_terms
    if isinstance(decision, Mapping):
        if "decision" in decision and not decision.get("contextual_variants"):
            nested = decision.get("decision")
            if not isinstance(nested, Mapping):
                return []
            decision = nested
    return contextual_terms.check_segments(decision, pairs, indexes=indexes)

# ---------------- 人工决策（唯一写路径） ----------------

def _log(state: Dict[str, Any], action: str, **fields: Any) -> None:
    state.setdefault("log", []).append({"at": _now_iso(), "action": action,
                                        **fields})


def record_concept_decision(
    state: Dict[str, Any],
    *,
    card: Optional[Dict[str, Any]] = None,
    member_keys: Optional[Sequence[str]] = None,
    preferred_target: Optional[str] = None,
    keep_variants: bool = False,
    exceptions: Optional[Sequence[dict]] = None,
    note: str = "",
    contextual_variants: Any = _UNSET,
    rejected_alternatives: Any = _UNSET,
    related_terms: Any = _UNSET,
    scope_note: Any = _UNSET,
    evidence_anchors: Any = _UNSET,
    status: Any = _UNSET,
    adopted_from: Optional[Dict[str, str]] = None,
    registry: Any = None,
) -> Dict[str, Any]:
    """记录一次人工概念决策（state 就地更新，返回归一化后的决策结构）。

    若已有卡片与本次键交集命中（概念后来长大/重复确认），合并进既有卡片
    而不是新建——这正是"不出现矛盾重复卡"的机制。给了 ``registry`` 时把
    首选译名写回各成员记录（``EntityRegistry.lock``），翻译侧复用既有 hint。
    旧的四个参数每次按原默认值重建记录；六个 #976 新字段未传时保留旧值，
    显式传空才清除。
    """
    decisions = normalize_concept_decisions(state)
    if card is not None:
        keys = [str(key) for key in card.get("member_keys") or []]
    else:
        keys = [_casefold(key) for key in member_keys or [] if _casefold(key)]
    keys = sorted({key for key in keys if key})
    if not keys:
        return decisions
    _existing_id, existing = _stored_decision(decisions, keys)
    if existing is not None:
        existing_members = list(existing.get("member_keys") or [])
        keys = sorted(set(keys) | set(existing_members))
        entry_id = card_id(existing_members)
    else:
        entry_id = card_id(keys)

    def optional(value: Any, field: str, normalizer: Any) -> tuple[Any, bool]:
        if value is not _UNSET:
            return normalizer(value), True
        if existing is not None and field in existing:
            return normalizer(existing.get(field)), True
        return None, False

    contextual, has_contextual = optional(
        contextual_variants, "contextual_variants",
        _normalize_contextual_variants)
    rejected, has_rejected = optional(
        rejected_alternatives, "rejected_alternatives",
        _normalize_rejected_alternatives)
    related, has_related = optional(
        related_terms, "related_terms", _normalize_nonempty_strings)
    scope, has_scope = optional(scope_note, "scope_note", _strip_text)
    anchors, has_anchors = optional(
        evidence_anchors, "evidence_anchors", _normalize_evidence_anchors)
    decision_status, has_status = optional(status, "status", _strip_text)
    contextual = contextual or []
    rejected = rejected or []
    preferred = _clean(preferred_target)
    keep = bool(keep_variants)
    if contextual:
        if preferred:
            raise ValueError(
                "该概念已有分译条件，不能直接改为统一译名；"
                "若确认改为统一译名，请同时显式传入 contextual_variants=[]。")
        keep = True
        preferred = ""
    elif keep:
        preferred = ""
    _validate_contextual_limits(contextual, rejected, anchors or [])
    entry = {
        "member_keys": keys,
        "preferred_target": preferred,
        "keep_variants": keep,
        "exceptions": normalize_concept_decisions({
            "cards": {"x": {"member_keys": keys,
                            "exceptions": list(exceptions or [])}}})["cards"]["x"]["exceptions"],
        "decided_at": _now_iso(),
        "note": _clean(note, 240),
    }
    if has_contextual:
        entry["contextual_variants"] = contextual
    if has_rejected:
        entry["rejected_alternatives"] = rejected
    if has_related:
        entry["related_terms"] = related
    if has_scope:
        entry["scope_note"] = scope
    if has_anchors:
        entry["evidence_anchors"] = anchors
    if has_status:
        entry["status"] = decision_status
    if adopted_from:  # 只在沿用时写；之后自己改判就不再是沿用来的
        entry["adopted_from"] = dict(adopted_from)
    if _existing_id and _existing_id != entry_id:
        decisions["cards"].pop(_existing_id, None)
    decisions["cards"][entry_id] = entry
    action = "keep" if keep else "decide"
    _log(decisions, action, card_id=entry_id,
         preferred_target=entry["preferred_target"], note=entry["note"])
    if registry is not None and entry["preferred_target"]:
        for key in keys:
            record = next((r for r in registry.records
                           if _casefold(r.get("source_form")) == key
                           or any(_casefold(alias) == key
                                  for alias in r.get("aliases") or [])), None)
            if record is not None:
                registry.lock(record.get("source_form"), entry["preferred_target"],
                              note=f"concept decision: {entry['note']}",
                              source="concept_decision")
    state.clear()
    state.update(decisions)
    return decisions


def split_concept_card(state: Dict[str, Any], form_a: str, form_b: str, *,
                       note: str = "", registry: Any = None) -> Dict[str, Any]:
    """人工断言两个 surface form 是不同概念：拆分既有卡，映射互不串。"""
    decisions = normalize_concept_decisions(state)
    key_a, key_b = _casefold(form_a), _casefold(form_b)
    if not key_a or not key_b or key_a == key_b:
        return decisions
    pair = sorted([key_a, key_b])
    if pair not in decisions["manual_splits"]:
        decisions["manual_splits"].append(pair)
        decisions["manual_splits"].sort()
    _hit_id, hit = _stored_decision(decisions, [key_a, key_b])
    if hit is not None:
        # 约定：第二个形式是"离开"的一方。它（及其探测键）离开卡片，
        # 卡片保留其余成员（含 key_a）。
        removed = {key_b} & set(hit.get("member_keys") or [])
        remaining = sorted(set(hit.get("member_keys") or []) - removed)
        decisions["cards"].pop(_hit_id, None)
        if remaining:
            moved = dict(hit)
            moved["member_keys"] = remaining
            decisions["cards"][card_id(remaining)] = moved
        if registry is not None:
            for key in removed:
                record = next((r for r in registry.records
                               if _casefold(r.get("source_form")) == key), None)
                if record is not None and record.get("status") == "locked":
                    # 拆出去的记录解除文档级锁定，恢复自己观察到的主流译法。
                    observed = consistency.spelling(record.get("observed_target")) \
                        or consistency.spelling(record.get("preferred_target"))
                    record["status"] = "reviewed"
                    record["provenance"] = "reviewed"
                    if observed:
                        record["preferred_target"] = observed
    _log(decisions, "split", forms=[key_a, key_b], note=_clean(note, 240))
    state.clear()
    state.update(decisions)
    return decisions
