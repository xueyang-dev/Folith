"""On-demand, read-only AI explanation for one review item (issue #525).

This module deliberately owns no Qt state and no job state.  The caller passes
a bounded packet plus an injected LLM callable, so a test can supply a fake
provider and assert the exact number of requests.  Nothing here writes to a
job: no HumanDecision, no ``resolved``, no triage record.  Results are cached
in memory by the packet fingerprint and dropped when the text changes.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Callable

from folith.privacy_mode import PrivacyModeBlockedError, privacy_mode_blocks

from . import explain_outcome as _explain_outcome

_log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are a read-only terminology reviewer. Judge whether the reported "
    "problem is real, explain why, suggest a change, and cite the evidence you "
    "used. Never decide anything: do not resolve, accept or edit any finding. "
    "In particular, a longer compound such as 'Crown colophon' may be a "
    "different term from the publisher 'Crown' even when it shares a prefix."
)


def fingerprint(packet: dict[str, Any]) -> str:
    """Stable hash of the *input* only — no model output, no clock."""
    payload = json.dumps(packet, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def cache_key(job_id: str, packet: dict[str, Any], *,
              connection: str = "") -> str:
    """Cache identity: task + segment + content + connection (#525 item 4).

    The packet fingerprint already changes when the text changes.  Adding the job
    and the connection means the same sentence explained in two books, or through
    two different review providers, is two entries — not one stale answer.  The
    key is never persisted.
    """
    item = packet.get("item") or {}
    segment = item.get("segment_index")
    identity = json.dumps(
        {"job": str(job_id or ""), "segment": segment,
         "packet": fingerprint(packet), "connection": str(connection or "")},
        ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _rough_token_count(text: str) -> int:
    value = str(text or "")
    if not value:
        return 0
    cjk = sum(1 for ch in value if "\u2e80" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af")
    return cjk + (len(value) - cjk + 3) // 4


def _mentions(haystack: str, needle: str) -> bool:
    n = str(needle or "").strip().casefold()
    return bool(n) and n in haystack


def build_state_packet(
    item: dict[str, Any],
    state: dict[str, Any] | None = None,
    *,
    char_limit: int = 12_000,
) -> dict[str, Any]:
    """Build a bounded, whitelisted packet from task state for one selected item (#525).

    Extracts matching glossary entries, entity-registry records, prior human/concept
    decisions, and any TM suggestion attached to the selected segment itself while
    never leaking paths, filenames, secrets, or unrelated segments.
    """
    st = state if isinstance(state, dict) else {}
    src = str(item.get("source") or "")
    tgt = str(item.get("target") or "")
    haystack = f"{src}\n{tgt}".casefold()
    seg_idx = item.get("segment_index")

    glossary_out: list[dict[str, Any]] = []
    raw_glossary = st.get("glossary") if isinstance(st.get("glossary"), list) else []
    matched_g, fallback_g = [], []
    for entry in raw_glossary:
        if not isinstance(entry, dict):
            continue
        clean = {
            k: entry[k]
            for k in ("source", "target", "note", "locked", "do_not_translate")
            if k in entry and entry[k] not in (None, "")
        }
        if not clean:
            continue
        if _mentions(haystack, clean.get("source", "")) or _mentions(haystack, clean.get("target", "")):
            matched_g.append(clean)
        elif len(fallback_g) < 12:
            fallback_g.append(clean)
    glossary_out = (matched_g + fallback_g)[:12]

    entities_out: list[dict[str, Any]] = []
    for rec in st.get("entity_registry") if isinstance(st.get("entity_registry"), list) else []:
        if not isinstance(rec, dict):
            continue
        terms = [rec.get("source_form"), rec.get("preferred_target")]
        aliases = rec.get("aliases")
        if isinstance(aliases, (list, tuple)):
            terms.extend(aliases)
        if not any(_mentions(haystack, t) for t in terms):
            continue
        clean_ent = {
            k: rec[k]
            for k in ("source_form", "preferred_target", "aliases", "locked", "category")
            if k in rec and rec[k] not in (None, "", [])
        }
        if clean_ent:
            entities_out.append(clean_ent)
        if len(entities_out) >= 12:
            break

    decisions_out: list[dict[str, Any]] = []
    for key in ("human_decisions", "concept_decisions"):
        raw_dec = st.get(key)
        rows = raw_dec.values() if isinstance(raw_dec, dict) else (raw_dec if isinstance(raw_dec, list) else [])
        for dec in rows:
            if not isinstance(dec, dict):
                continue
            same_seg = isinstance(seg_idx, int) and dec.get("segment_index") == seg_idx
            term_match = any(
                _mentions(haystack, dec.get(field, ""))
                for field in ("source_form", "source", "entity", "target", "preferred_target")
            )
            if not (same_seg or term_match):
                continue
            clean_dec = {
                k: dec[k]
                for k in ("action", "decision", "source_form", "target", "preferred_target", "reason", "segment_index")
                if k in dec and dec[k] not in (None, "")
            }
            if clean_dec:
                decisions_out.append(clean_dec)
            if len(decisions_out) >= 6:
                break
        if len(decisions_out) >= 6:
            break

    tm_out: list[dict[str, Any]] = []
    pairs = st.get("pairs") if isinstance(st.get("pairs"), list) else []
    if isinstance(seg_idx, int) and 0 <= seg_idx < len(pairs) and isinstance(pairs[seg_idx], dict):
        pair = pairs[seg_idx]
        if pair.get("tm_match") or pair.get("from_tm") or pair.get("tm_context_conflict"):
            tm_out.append({
                k: pair[k]
                for k in ("tm_match", "from_tm", "tm_context_conflict", "tm_review_reason")
                if k in pair and pair[k] not in (None, "")
            })

    return build_packet(
        item,
        state=st,
        surrounding=None,
        glossary=glossary_out or None,
        tm=tm_out or None,
        entities=entities_out or None,
        prior_decisions=decisions_out or None,
        char_limit=char_limit,
    )


def build_packet(item: dict[str, Any], *, state: dict[str, Any] | None = None,
                 surrounding: list[dict[str, Any]] | None = None,
                 glossary: list[dict[str, Any]] | None = None,
                 tm: list[dict[str, Any]] | None = None,
                 entities: list[dict[str, Any]] | None = None,
                 prior_decisions: list[dict[str, Any]] | None = None,
                 char_limit: int = 12_000) -> dict[str, Any]:
    """Build a bounded explanation packet from already-available context.

    Caps every list so one pathological item cannot blow up the prompt; callers
    pass the same data the review packet already derives, so no new unbounded
    traversal happens here.
    """

    def cap(rows: Any, n: int = 12) -> list[Any]:
        return list(rows or [])[:n]

    packet = {
        "item": {k: item.get(k) for k in
                 ("source", "target", "reason", "type", "segment_index")
                 if k in item},
        "surrounding": cap(surrounding),
        "glossary": cap(glossary),
        "translation_memory": cap(tm, 6),
        "entity_registry": cap(entities, 12),
        "prior_decisions": cap(prior_decisions, 6),
        "job_language": (state or {}).get("target_lang", ""),
    }
    # Deterministic truncation by serialized size: keep the head of each list,
    # then cut the item text itself - a single 20k-character paragraph must not
    # exceed the limit either (#525 item 3).
    text = json.dumps(packet, ensure_ascii=False, default=str)
    if len(text) > char_limit:
        packet["surrounding"] = cap(packet["surrounding"], 4)
        packet["glossary"] = cap(packet["glossary"], 4)
        packet["translation_memory"] = cap(packet["translation_memory"], 2)
        packet["truncated"] = True
        text = json.dumps(packet, ensure_ascii=False, default=str)
    if len(text) > char_limit:
        def shrink(value):
            if isinstance(value, str):
                return value if len(value) <= budget else value[:budget] + "…"
            if isinstance(value, dict):
                return {k: shrink(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [shrink(v) for v in value]
            return value

        budget = max(120, char_limit // 8)
        packet = shrink(packet)
        # Keep shrinking until the serialized packet fits: a pathological item
        # with many long lists must not get through just because each list was
        # capped (the cap is on elements, not on their size).
        while budget > 40 and len(
                json.dumps(packet, ensure_ascii=False, default=str)) > char_limit:
            budget //= 2
            packet = shrink(packet)
        packet["truncated"] = True
    return packet


class ExplanationCache:
    """In-memory cache keyed by the input fingerprint (never persisted)."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Any]] = {}

    def get(self, packet: dict[str, Any]) -> dict[str, Any] | None:
        return self._entries.get(fingerprint(packet))

    def put(self, packet: dict[str, Any], result: dict[str, Any]) -> None:
        self._entries[fingerprint(packet)] = dict(result)

    def clear(self) -> None:
        self._entries.clear()


def explain(packet: dict[str, Any], *, call: Callable[..., str],
            cache: ExplanationCache | None = None,
            provider: str = "", api_key: str = "", model: str = "",
            base_url: str = "", key: str = "",
            may_forward: bool = False) -> dict[str, Any]:
    """Run exactly one model call for a new fingerprint; return a result dict.

    ``call`` has the same signature as ``core.call_llm``.  Any exception is
    returned as an error result — the UI must show failure, never a decision.
    """
    blocked = privacy_mode_blocks(
        "ai_explain", provider=provider, base_url=base_url,
        may_forward=bool(may_forward))
    if blocked:
        return {"ok": False, "error": blocked, "blocked_by_privacy_mode": True,
                "cached": False, "calls": 0}
    cache = cache or ExplanationCache()
    cached = cache.get(packet) if not key else cache._entries.get(key)  # noqa: SLF001 - same module
    if cached is not None:
        return {**cached, "cached": True, "calls": 0}
    user_prompt = json.dumps(packet, ensure_ascii=False, sort_keys=True, default=str)
    try:
        text = call(provider, api_key, model, SYSTEM_PROMPT, user_prompt,
                    base_url=base_url or None)
    except PrivacyModeBlockedError as exc:
        return {"ok": False, "error": str(exc), "blocked_by_privacy_mode": True,
                "cached": False, "calls": 0}
    except Exception as exc:  # noqa: BLE001 - surfaced as an error state, never swallowed
        return {"ok": False, "error": str(exc), "cached": False, "calls": 1}
    rendered_text = str(text or "")
    if not rendered_text.strip():
        failure = _explain_outcome.classify(text)
        _log.warning("%s", _explain_outcome.log_line(failure, text))
        return {"ok": False, "text": "", "error": "", "failure": failure,
                "cached": False, "calls": 1,
                **_explain_outcome.diagnostics(text)}
    in_tokens = _rough_token_count(SYSTEM_PROMPT) + _rough_token_count(user_prompt)
    out_tokens = _rough_token_count(rendered_text)
    result = {
        "ok": True,
        "text": rendered_text,
        "failure": "",
        "cached": False,
        "calls": 1,
        "tokens": {
            "input": in_tokens,
            "output": out_tokens,
            "total": in_tokens + out_tokens,
        },
    }
    if key:
        cache._entries[key] = dict(result)  # noqa: SLF001 - same module
    else:
        cache.put(packet, result)
    return result
