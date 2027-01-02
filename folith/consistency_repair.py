"""Targeted consistency repair suggestions for detected term/entity conflicts (#794).

The existing detectors report *what* is inconsistent: Terminology QA reports
locked/core-term violations and cross-segment drift, validation reports entity
conflicts, and the entity registry records observed variants.  This module turns
those detections into narrow, deterministic repair suggestions: exact per-segment
``before``/``after`` rows, with a stable identity and the source phrase that
anchors each row.

Design contracts
----------------
* **Suggestion only.** Computing suggestions never mutates the task state and
  never edits a translation.  Applying a suggestion is a separate, explicit step
  that revalidates the complete preview under the task lock and writes only the
  selected rows through the existing translation-truth path.
* **No new persisted fields.** Suggestions are derived on demand from the
  current state.  Applying uses the existing pair fields, findings refresh and
  terminology replacement history shape; old tasks need no migration.
* **Same source, different sense.** When a source form is both a work title and
  a plain concept (issue #866), the two entries are repaired independently:
  title repairs only touch title-usage source occurrences, concept repairs leave
  title-marked target spans alone, and ordinary occurrences stay untouched.
* **Human work and language evidence stay protected.** Excluded, read-only,
  human-edited/accepted segments and quoted metalinguistic examples are never
  put into the rewrite rows; they are reported separately as ``protected`` so
  the operator can inspect them without a batch sweep.
* **No guessing.** A missing preferred translation is only rewritten when a
  concrete wrong form is known (a forbidden rendering, a leaked source form, a
  recorded observed variant, or a finding's span).  Otherwise the segment is
  listed under ``manual`` for a human decision.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Mapping, Optional, Sequence

from . import book_bible as _book_bible
from . import book_bible_guard as _guard
from . import concept_cards as _concept_cards
from . import consistency
from . import delivery as _delivery
from . import metalinguistic as _meta
from . import models
from . import terminology as _terminology
from . import terminology_variants as _tv
from . import translation_candidates as _candidates
from .entity_registry import EntityRegistry, record_usage

__all__ = [
    "suggestions",
    "preview",
    "find",
    "REPAIR_PREFIX",
]

REPAIR_PREFIX = "cr-"

KIND_ENTITY = "entity_conflict"
KIND_GLOSSARY = "glossary_consistency"

#: Placeholder text used by ``detect_glossary_conflicts`` when the concrete
#: nonpreferred rendering is unknown.  It is not a translation to search for.
_UNKNOWN_SPAN = "未使用首选译名"

_CHINESE_PAREN_RE = consistency._CHINESE_PAREN_RE

_PROTECT_HUMAN = "human_target"
_PROTECT_READONLY = "readonly_segment"
_PROTECT_EXCLUDED = "excluded_segment"
_PROTECT_CONCEPT_EXCEPTION = "concept_exception"
_PROTECT_METALINGUISTIC = "metalinguistic_evidence"

_UNTRANSLATED_EDGE_RE = re.compile(r"^[\s\d.,;:!?()\[\]{}“”‘’\"'。，；：！？（）【】《》—–-]+|"
                                   r"[\s\d.,;:!?()\[\]{}“”‘’\"'。，；：！？（）【】《》—–-]+$")
_LATIN_RUN_RE = re.compile(
    r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'’.\-]*"
    r"(?:[\s,:;&\-–/()]+[A-Za-zÀ-ÖØ-öø-ÿ0-9'’.\-]+){3,}")
_LATIN_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]{2,}")


def _is_untranslated_segment(source: str, target: str) -> bool:
    """True when *target* essentially equals *source* (untranslated line/citation)."""
    src = _UNTRANSLATED_EDGE_RE.sub("", re.sub(r"\s+", " ", str(source or "")))
    tgt = _UNTRANSLATED_EDGE_RE.sub("", re.sub(r"\s+", " ", str(target or "")))
    if not src or not tgt:
        return False
    return (_terminology.normalize_match_text(src).casefold()
            == _terminology.normalize_match_text(tgt).casefold())


def _in_foreign_citation_span(text: str, start: int, end: int) -> bool:
    """True when ``text[start:end]`` sits inside a 4+-word Latin title/citation run."""
    if not text or not _terminology._CJK_RE.search(text):
        return False
    matched_text = text[start:end]
    if not matched_text or not matched_text.isascii():
        return False
    for match in _LATIN_RUN_RE.finditer(text):
        if match.start() <= start and end <= match.end():
            if len(_LATIN_WORD_RE.findall(match.group(0))) >= 4:
                return True
    return False


def _would_nest_quotes(target: str, start: int, end: int, replacement: str) -> bool:
    """Avoid splicing a quote-containing replacement into already-quoted text."""
    rep = str(replacement or "")
    if not any(ch in rep for ch in ('“', '”', '"')):
        return False
    left = target[max(0, start - 1):start]
    right = target[end:min(len(target), end + 1)]
    if left in ('“', '"') and right in ('”', '"'):
        return True
    return consistency.has_unbalanced_quotes(rep)

_PROTECT_LABELS = {
    _PROTECT_HUMAN: "人工改写或确认过的译文，批量回修不会覆盖",
    _PROTECT_READONLY: "只读段落（导入文件），需要逐段处理",
    _PROTECT_EXCLUDED: "已排除段落，不进入译文与交付",
    _PROTECT_CONCEPT_EXCEPTION: "已批准的概念段落例外，保留该译法",
    _PROTECT_METALINGUISTIC: "正文语言例证/被讨论词形，修改会破坏论证证据",
    "pending_candidate": "已有在审候选，统一修改不会覆盖",
    "cat_draft": "CAT 未落盘草稿，统一修改不会覆盖",
    "human_confirmed": "人工已确认的译文，批量回修不会覆盖",
    "locked": "已锁定段落，批量回修不会覆盖",
}


def _digest(*parts: Any) -> str:
    payload = "\u241f".join(str(part or "") for part in parts)
    return hashlib.blake2s(payload.encode("utf-8"), digest_size=12).hexdigest()


def _repair_id(kind: str, identity: str, preferred: str,
               observed: Sequence[str], usage: str = "") -> str:
    return REPAIR_PREFIX + _digest(
        kind, identity, preferred, "|".join(sorted(set(observed or ()))), usage)


def _entries(state: Mapping[str, Any]) -> list:
    raw = state.get("glossary") or (state.get("glossary_frozen") or {}).get("entries") or []
    return models.normalize_glossary(raw)


def _section_for(profile: Mapping[str, Any], index: int) -> Optional[str]:
    for section in (profile or {}).get("sections") or []:
        try:
            start = int(section.get("start_segment"))
            end = int(section.get("end_segment"))
        except (TypeError, ValueError):
            continue
        if start <= index <= end:
            return str(section.get("section_id") or section.get("id") or "")
    return None


def _scope_applies(entry: Mapping[str, Any], index: int,
                   section_id: Optional[str]) -> bool:
    scope = str(entry.get("scope") or "").strip()
    if models.is_book_wide_scope(scope):
        return True
    if scope.startswith("section:"):
        return section_id == scope[8:]
    if scope.startswith("segment:"):
        return str(index) == scope[8:]
    return False


def _entry_keys(entry: Mapping[str, Any]) -> list:
    keys = []
    for form in [entry.get("source"), *(entry.get("source_aliases") or [])]:
        key = _tv.casefold_key(form)
        if key and key not in keys:
            keys.append(key)
    return keys


def _entry_identity_forms(entry: Mapping[str, Any]) -> set:
    return {form.casefold() for form in _terminology.matching_source_forms(entry)}


def _is_book_title_concept(entry: Mapping[str, Any]) -> bool:
    if not _terminology.is_core_concept_entry(entry):
        return False
    note = str(entry.get("note") or "")
    origin = str(entry.get("origin") or "").strip()
    return ("书名" in note or "副标题" in note
            or origin in {"book_title", "book_title_core"})


def _title_sense(entry: Mapping[str, Any]) -> bool:
    preferred = str(entry.get("preferred") or entry.get("target") or "")
    return _terminology.has_title_marks(preferred) or _is_book_title_concept(entry)


def _sibling_entries(entry: Mapping[str, Any], entries: Sequence[Mapping[str, Any]]) -> list:
    keys = set(_entry_keys(entry))
    if not keys:
        return [entry]
    return [other for other in entries
            if other is entry or (set(_entry_keys(other)) & keys)]


def _entry_usage(entry: Mapping[str, Any], entries: Sequence[Mapping[str, Any]]) -> str:
    """Derive title-vs-plain usage from existing fields without a new schema.

    Only a same-source group that actually contains both senses needs the
    usage-aware matcher.  A lone work-title entry keeps the historical
    ``entry_source_hit`` rules (#863/#866); a lone plain concept keeps the
    case-insensitive semantics ordinary glossary terms always had.
    """
    siblings = _sibling_entries(entry, entries)
    if len(siblings) < 2:
        return ""
    title_flags = {_title_sense(item) for item in siblings}
    if len(title_flags) < 2:
        return ""
    return _terminology.USAGE_WORK_TITLE if _title_sense(entry) else _terminology.USAGE_PLAIN


def _source_hit(entry: Mapping[str, Any], source: str, usage: str,
                matcher: Optional[_terminology.CompiledGlossary] = None,
                entries: Optional[Sequence[Mapping[str, Any]]] = None) -> bool:
    if not source:
        return False
    if usage == _terminology.USAGE_WORK_TITLE:
        return any(_terminology.term_matches(form, source, usage=usage)
                   for form in _terminology.source_forms(entry))
    if usage == _terminology.USAGE_PLAIN:
        return any(_terminology.term_matches(form, source, usage=usage)
                   for form in _terminology.source_forms(entry))
    return _terminology.entry_source_hit(entry, source, matcher,
                                         entries=entries)


def _decision_for(entry: Mapping[str, Any], state: Mapping[str, Any],
                  usage: str) -> Optional[Dict[str, Any]]:
    # A work-title sense is a different referent from the plain concept; do not
    # let a concept decision for the same surface form suppress/redirect it.
    if usage == _terminology.USAGE_WORK_TITLE or _title_sense(entry):
        return None
    return _concept_cards.decision_for_keys(
        state.get("concept_decisions"), _entry_keys(entry))


def _decision_exception(decision: Optional[Mapping[str, Any]], index: int,
                        section_id: Optional[str]) -> Optional[str]:
    for exception in (decision or {}).get("exceptions") or []:
        scope = str(exception.get("scope") or "")
        target = str(exception.get("target") or "").strip()
        if not target:
            continue
        if scope == f"segment:{index}" or (
                scope.startswith("section:") and section_id and scope[8:] == section_id):
            return target
    return None


def _protected_segment(state: Mapping[str, Any], index: int,
                       source: str, target: str) -> str:
    """Return a protection token, or ``""`` when the segment may be repaired."""
    pair = (state.get("pairs") or [])[index] if 0 <= index < len(state.get("pairs") or []) else {}
    if _candidates.locked_protection(pair):
        return _PROTECT_HUMAN
    if pair.get("readonly"):
        return _PROTECT_READONLY
    profile = state.get("document_profile") or {}
    candidates = _meta.candidates_from_profile(profile, segment_index=index)
    if _meta.protection_enabled(profile):
        candidates = list(candidates) + _meta.extract_candidates(source)
    for candidate in candidates:
        text = str((candidate or {}).get("text") or "")
        if not text:
            continue
        if _meta.preserved_form_present(text, source) \
                or _meta.preserved_form_present(text, target):
            return _PROTECT_METALINGUISTIC
    marks = _guard.protection_marks(
        pair, state=state,
        drafts=state.get("drafts") if isinstance(state, Mapping) else None,
        uid=str(pair.get(_candidates.SEGMENT_UID_FIELD) or ""), index=index)
    for token in ("pending_candidate", "cat_draft", "human_confirmed", "locked"):
        if token in marks:
            return token
    return ""


def _protected_spans(text: str, known_forms: Sequence[str],
                     wrong_forms: set) -> list:
    spans = [(m.start("paren"), m.end("paren")) for m in _CHINESE_PAREN_RE.finditer(text)]
    for form in known_forms or ():
        spell = consistency.spelling(form)
        if not spell or spell.casefold() in wrong_forms:
            continue
        for start, end in _terminology.term_spans(spell, text):
            spans.append((start, end))
    return spans


def _inside(spans, start: int, end: int) -> bool:
    return any(s <= start and end <= e for s, e in spans)


def _title_enclosed(text: str, start: int, end: int) -> bool:
    return bool(_terminology.title_marked_span(text, start, end)
                or consistency._enclosing_title_form(text, start, end))


def _replacement_text(approved: str, in_title: bool) -> str:
    approved = str(approved or "").strip()
    if _terminology.has_title_marks(approved) and in_title:
        return consistency.spelling(approved)
    return approved


def _rewrite_target(target: str, wrong_forms: Sequence[str],
                    approved: str, *, usage: str,
                    known_forms: Sequence[str],
                    known_source_forms: Sequence[str] = ()) -> tuple:
    """Replace known wrong forms in *target* with *approved*.

    Returns ``(after, matched_forms)``.  Only matches that are anchored to the
    term (caller already verified the source phrase) and not inside protected
    longer forms, title-marked spans of a plain sense, foreign citation runs,
    or parenthetical glosses are rewritten.
    """
    wrong = []
    seen = set()
    for form in wrong_forms or ():
        text = str(form or "").strip()
        if not text or text == _UNKNOWN_SPAN:
            continue
        key = text.casefold()
        if key in seen or key == str(approved or "").strip().casefold():
            continue
        seen.add(key)
        wrong.append(text)
    if not wrong:
        return target, []
    wrong.sort(key=len, reverse=True)
    combined_known = list(known_forms or ())
    if known_source_forms:
        wrong_cf = {form.casefold() for form in wrong}
        for form in known_source_forms:
            spell = consistency.spelling(form)
            if (spell and spell.casefold() not in wrong_cf
                    and any(len(spell) > len(w) and w.casefold() in spell.casefold()
                            for w in wrong)):
                combined_known.append(spell)
    protected_spans = _protected_spans(
        target, combined_known, {form.casefold() for form in wrong})
    spans = []
    matched = []
    for form in wrong:
        for start, end in _terminology.term_spans(form, target):
            if _inside(protected_spans, start, end):
                continue
            if _in_foreign_citation_span(target, start, end):
                continue
            if _would_nest_quotes(target, start, end, approved):
                continue
            in_title = _title_enclosed(target, start, end)
            if usage == _terminology.USAGE_PLAIN and in_title:
                continue
            if any(a <= start and end <= b for a, b, _form, _title in spans):
                continue
            spans.append((start, end, form, in_title))
    if not spans:
        return target, []
    spans.sort()
    pieces = []
    cursor = 0
    for start, end, form, in_title in spans:
        if start < cursor:
            continue
        pieces.append(target[cursor:start])
        pieces.append(_replacement_text(approved, in_title))
        cursor = end
        if form not in matched:
            matched.append(form)
    pieces.append(target[cursor:])
    after = "".join(pieces)
    return (after, matched) if after != target else (target, [])


def _known_glossary_wrong_forms(entry: Mapping[str, Any], state: Mapping[str, Any],
                                entries: Sequence[Mapping[str, Any]],
                                usage: str) -> list:
    preferred = str(entry.get("preferred") or entry.get("target") or "").strip()
    preferred_cf = preferred.casefold()
    forms = []
    seen = set()

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if not text or text == _UNKNOWN_SPAN or text.casefold() == preferred_cf:
            return
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            forms.append(text)

    for form in entry.get("forbidden") or []:
        add(form)

    # The source phrase kept untranslated (iGhetti / Gauf / the Strip) is a
    # concrete wrong form unless the preferred translation intentionally keeps
    # the source substring (BERT -> BERT模型).
    if not _terminology.entry_source_hit(entry, preferred):
        for form in sorted(_terminology.matching_source_forms(entry),
                           key=len, reverse=True):
            if form.casefold() not in preferred_cf:
                add(form)

    # Recorded observations for the same term (same referent sense when the
    # source form is ambiguous) are known renderings, not guesses.
    source_keys = _entry_identity_forms(entry)
    for record in EntityRegistry(state.get("entity_registry") or []).records:
        if record.get("status") == "rejected":
            continue
        record_forms = {
            str(record.get("source_form") or "").strip().casefold(),
            *(str(alias or "").strip().casefold() for alias in record.get("aliases") or []),
        } - {""}
        if not (record_forms & source_keys):
            continue
        if usage and record_usage(record) != usage:
            continue
        for observation in record.get("observations") or []:
            if not isinstance(observation, Mapping):
                continue
            add(observation.get("target") or observation.get("observed_target"))

    # Concrete spans kept on open findings (legacy/custom findings included).
    entry_id = str(entry.get("id") or "")
    for finding in state.get("findings") or []:
        if not isinstance(finding, Mapping) or finding.get("resolved"):
            continue
        if str(finding.get("category") or "") != "terminology_consistency":
            continue
        if entry_id and str(finding.get("entry_id") or "") not in ("", entry_id):
            continue
        source = str(finding.get("source") or finding.get("source_span") or "").strip()
        if source and source.casefold() not in source_keys \
                and source.casefold() not in {f.casefold() for f in _terminology.source_forms(entry)}:
            continue
        if entry_id and not finding.get("entry_id") and source and source.casefold() not in source_keys:
            continue
        add(finding.get("target_span"))
        add(finding.get("observed_target"))
    return forms


def _finding_ids_for_entry(entry: Mapping[str, Any], state: Mapping[str, Any]) -> list:
    entry_id = str(entry.get("id") or "")
    source_keys = _entry_identity_forms(entry) | {f.casefold() for f in _entry_keys(entry)}
    ids = []
    for position, finding in enumerate(state.get("findings") or []):
        if not isinstance(finding, Mapping) or finding.get("resolved"):
            continue
        if str(finding.get("category") or "") != "terminology_consistency":
            continue
        fid = entry_id and str(finding.get("entry_id") or "") == entry_id
        source_hit = str(finding.get("source") or finding.get("source_span") or "").strip().casefold() in source_keys
        if not (fid or (not finding.get("entry_id") and source_hit)):
            continue
        found_id = str(finding.get("finding_id") or finding.get("id")
                       or _delivery.finding_id(dict(finding)) or "")
        if found_id:
            ids.append(found_id)
    return sorted(set(ids))


def _glossary_suggestion(entry: Mapping[str, Any], state: Mapping[str, Any],
                         entries: Sequence[Mapping[str, Any]], known_forms, known_source_forms) -> Optional[Dict[str, Any]]:
    if str(entry.get("behavior") or "translate") != "translate":
        return None
    if str(entry.get("status") or "") not in ("locked", "provisional"):
        return None
    preferred = str(entry.get("preferred") or entry.get("target") or "").strip()
    source_term = str(entry.get("source") or "").strip()
    if not preferred or not source_term:
        return None
    siblings = _sibling_entries(entry, entries)
    # Two entries with the same source and scope but different approved targets
    # are an unresolved glossary conflict: do not pick a winner in a repair.
    same_scope_same_sense = [
        other for other in siblings
        if other is not entry
        and str(other.get("behavior") or "translate") == "translate"
        and str(other.get("status") or "") in ("locked", "provisional")
        and _scope_key(other) == _scope_key(entry)
        and _title_sense(other) == _title_sense(entry)
        and str(other.get("preferred") or other.get("target") or "").strip().casefold()
        != preferred.casefold()
    ]
    if same_scope_same_sense:
        return None
    usage = _entry_usage(entry, entries)
    decision = _decision_for(entry, state, usage)
    if decision and decision.get("keep_variants"):
        return None
    approved_document = preferred
    if decision and decision.get("preferred_target") and not _title_sense(entry):
        approved_document = str(decision["preferred_target"]).strip() or preferred
    wrong_forms = _known_glossary_wrong_forms(entry, state, entries, usage)
    pairs = state.get("pairs") or []
    profile = state.get("document_profile") or {}
    matcher = _terminology.compiled_glossary(entries)
    rows = []
    protected = []
    manual = []
    observed_used = set()
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            continue
        if pair.get("excluded"):
            continue
        source = str(pair.get("source") or "")
        target = str(pair.get("target") or "")
        if not source or not target.strip():
            continue
        section_id = _section_for(profile, index)
        if not _scope_applies(entry, index, section_id):
            continue
        if not _source_hit(entry, source, usage, matcher, entries=entries):
            continue
        approved = approved_document
        exception = _decision_exception(decision, index, section_id)
        if exception:
            approved = exception
        if _terminology.term_matches(approved, target):
            continue
        protection = _protected_segment(state, index, source, target)
        if protection:
            protected.append({"index": index, "reason": protection,
                              "label": _PROTECT_LABELS.get(protection, protection),
                              "before": target})
            continue
        if consistency.has_unbalanced_quotes(approved):
            manual.append({"index": index, "source": source, "before": target,
                           "reason": "malformed_preferred_target"})
            continue
        if _is_untranslated_segment(source, target):
            manual.append({"index": index, "source": source, "before": target,
                           "reason": "untranslated_segment"})
            continue
        after, matched = _rewrite_target(
            target, wrong_forms, approved, usage=usage,
            known_forms=known_forms, known_source_forms=known_source_forms)
        if matched and after != target:
            rows.append({
                "index": index,
                "uid": str(pair.get(_candidates.SEGMENT_UID_FIELD) or ""),
                "source": source,
                "before": target,
                "after": after,
                "observed": sorted(matched),
            })
            observed_used.update(matched)
        else:
            reason_code = "missing_preferred"
            for form in wrong_forms:
                for s, e in _terminology.term_spans(str(form or ""), target):
                    if _in_foreign_citation_span(target, s, e):
                        reason_code = "inside_foreign_citation"
                        break
                    if _would_nest_quotes(target, s, e, approved):
                        reason_code = "malformed_preferred_target"
                        break
                if reason_code != "missing_preferred":
                    break
            manual.append({"index": index, "source": source, "before": target,
                           "reason": reason_code})
    if not rows and not manual:
        return None
    observed_sorted = sorted(observed_used)
    repair_id = _repair_id(KIND_GLOSSARY, str(entry.get("id") or source_term),
                           approved_document, observed_sorted, usage)
    return {
        "repair_id": repair_id,
        "kind": KIND_GLOSSARY,
        "entry_id": str(entry.get("id") or ""),
        "source": source_term,
        "preferred_target": approved_document,
        "observed_targets": observed_sorted,
        "usage": usage,
        "segment_indexes": [row["index"] for row in rows],
        "manual_indexes": [row["index"] for row in manual],
        "changes": rows,
        "protected": protected,
        "manual": manual,
        "finding_ids": _finding_ids_for_entry(entry, state),
        "summary": f"按已确认译名「{approved_document}」回修术语「{source_term}」",
    }


def _entity_source_keys(record: Mapping[str, Any]) -> set:
    forms = [record.get("source_form"), *(record.get("aliases") or [])]
    return {consistency.spelling(form).casefold() for form in forms
            if consistency.spelling(form)}


def _scope_key(entry: Mapping[str, Any]) -> str:
    scope = str(entry.get("scope") or "").strip()
    return "document" if models.is_book_wide_scope(scope) else scope


def _entity_suggestion(record: Mapping[str, Any], state: Mapping[str, Any],
                       decisions: Any, known_forms: Sequence[str], known_source_forms,
                       records: Sequence[Mapping[str, Any]] = ()) -> Optional[Dict[str, Any]]:
    from . import consistency as _consistency

    pairs = state.get("pairs") or []
    if record.get("status") == "rejected":
        return None
    keys = [_tv.casefold_key(record.get("source_form"))]
    keys += [_tv.casefold_key(alias) for alias in record.get("aliases") or []]
    decision = _concept_cards.decision_for_keys(decisions, keys)
    usage = record_usage(record)
    source_keys = _entity_source_keys(record)
    ambiguous = any(
        other is not record
        and str(other.get("status") or "") != "rejected"
        and record_usage(other) != usage
        and (_entity_source_keys(other) & source_keys)
        for other in records)
    if decision and decision.get("keep_variants"):
        return None
    # Per-record live finding: same source title/concept records stay separate.
    live = _consistency.findings(
        [dict(record)], pairs, decisions, known_forms=list(known_forms),
        known_source_forms=known_source_forms,
        usage=(usage if ambiguous else None),
        document_profile=state.get("document_profile"))
    if not live:
        return None
    finding = live[0]
    preferred = str(record.get("preferred_target") or "").strip()
    if decision and decision.get("preferred_target") and usage != _terminology.USAGE_WORK_TITLE:
        preferred = str(decision["preferred_target"]).strip() or preferred
    if not preferred:
        return None
    preview = _consistency.preview(
        record, pairs, preferred, known_forms=known_forms,
        known_source_forms=known_source_forms,
        full_scan=True, usage=(usage if ambiguous else None))
    profile = state.get("document_profile") or {}
    rows = []
    protected = []
    manual = []
    malformed_preferred = _consistency.has_unbalanced_quotes(preferred)
    for change in preview:
        index = change["index"]
        if not 0 <= index < len(pairs):
            continue
        pair = pairs[index]
        section_id = _section_for(profile, index)
        exception = _decision_exception(decision, index, section_id)
        source = str(change.get("source") or pair.get("source") or "")
        before = str(pair.get("target") or "")
        after = str(change.get("after") or "")
        if exception and _terminology.term_matches(exception, before):
            protected.append({"index": index, "reason": _PROTECT_CONCEPT_EXCEPTION,
                              "label": _PROTECT_LABELS[_PROTECT_CONCEPT_EXCEPTION],
                              "before": before})
            continue
        protection = _protected_segment(state, index, source, before)
        if protection:
            protected.append({"index": index, "reason": protection,
                              "label": _PROTECT_LABELS.get(protection, protection),
                              "before": before})
            continue
        if malformed_preferred:
            manual.append({"index": index, "source": source, "before": before,
                           "reason": "malformed_preferred_target"})
            continue
        if _is_untranslated_segment(source, before):
            manual.append({"index": index, "source": source, "before": before,
                           "reason": "untranslated_segment"})
            continue
        # 若原译文中的待替换英文片段位于 >=4 词的外文书目/引文内部，
        # 或替换会导致引号嵌套（如“港口的持续“再分级””），转交人工而非局部硬替换。
        change_before = str(change.get("before") or before)
        skip_reason = ""
        for variant in (finding.get("observed_targets") or ()):
            v_text = str(variant or "").strip()
            if not v_text or v_text.casefold() == _consistency.spelling(preferred).casefold():
                continue
            for s, e in _terminology.term_spans(v_text, change_before):
                if _in_foreign_citation_span(change_before, s, e):
                    skip_reason = "inside_foreign_citation"
                    break
                if _would_nest_quotes(change_before, s, e, preferred):
                    skip_reason = "malformed_preferred_target"
                    break
            if skip_reason:
                break
        if skip_reason:
            manual.append({"index": index, "source": source, "before": before,
                           "reason": skip_reason})
            continue
        rows.append({
            "index": index,
            "uid": str(pair.get(_candidates.SEGMENT_UID_FIELD) or ""),
            "source": source,
            "before": change_before,
            "after": after,
            "readonly": bool(change.get("readonly")),
        })
    if not rows and not manual:
        return None
    observed = sorted({str(value) for value in finding.get("observed_targets") or []
                       if str(value or "").strip()})
    repair_id = _repair_id(
        KIND_ENTITY, str(record.get("id") or record.get("source_form") or ""),
        preferred, observed, usage)
    finding_ids = sorted({
        str(item.get("finding_id") or item.get("id")
            or _delivery.finding_id(dict(item)) or "")
        for item in (state.get("findings") or [])
        if isinstance(item, Mapping) and item.get("type") == "entity_conflict"
        and not item.get("resolved")
        and str(item.get("source") or "") == str(record.get("source_form") or "")
    } - {""})
    return {
        "repair_id": repair_id,
        "kind": KIND_ENTITY,
        "entity_id": str(record.get("id") or ""),
        "source": str(record.get("source_form") or ""),
        "preferred_target": preferred,
        "observed_targets": observed,
        "usage": usage,
        "segment_indexes": [row["index"] for row in rows],
        "changes": rows,
        "protected": protected,
        "manual": manual,
        "finding_ids": finding_ids,
        "summary": f"按已确认译名「{preferred}」回修实体「{record.get('source_form')}」",
    }


def _unregistered_entity_suggestion(
    candidate: Mapping[str, Any],
    state: Mapping[str, Any],
    known_forms: Sequence[str],
    known_source_forms: Any,
) -> Optional[Dict[str, Any]]:
    """Build a read-only preview item for a detected unregistered name."""
    pairs = state.get("pairs") or []
    preferred = str(candidate.get("preferred_target") or "").strip()
    source_form = str(candidate.get("source_form") or "").strip()
    if not preferred or not source_form:
        return None
    observed = sorted({
        str(value).strip() for value in candidate.get("observed_targets") or []
        if str(value or "").strip()})
    rows = [row for row in candidate.get("rows") or []
            if isinstance(row, Mapping) and isinstance(row.get("index"), int)
            and not isinstance(row.get("index"), bool)
            and 0 <= row["index"] < len(pairs)]
    changes: list = []
    protected: list = []
    manual: list = []
    malformed_preferred = consistency.has_unbalanced_quotes(preferred)
    for row in rows:
        index = int(row["index"])
        pair = pairs[index]
        if not isinstance(pair, Mapping):
            continue
        source = str(row.get("source") or pair.get("source") or "")
        before = str(row.get("target") or pair.get("target") or "")
        variants = sorted({
            str(variant).strip() for variant in row.get("variants") or []
            if str(variant or "").strip()
            and str(variant).casefold() != preferred.casefold()})
        if not variants:
            continue
        protection = _protected_segment(state, index, source, before)
        if protection:
            protected.append({
                "index": index, "reason": protection,
                "label": _PROTECT_LABELS.get(protection, protection),
                "before": before})
            continue
        if malformed_preferred:
            manual.append({"index": index, "source": source, "before": before,
                           "reason": "malformed_preferred_target"})
            continue
        if _is_untranslated_segment(source, before):
            manual.append({"index": index, "source": source, "before": before,
                           "reason": "untranslated_segment"})
            continue
        wrong = {variant.casefold() for variant in variants}
        protected_forms = {preferred}
        for form in [*observed, *known_forms, source_form, *(
                known_source_forms.keys() if isinstance(known_source_forms, Mapping)
                else known_source_forms or ())]:
            text = str(form or "").strip()
            if not text or text.casefold() == preferred.casefold():
                continue
            if text.casefold() in wrong:
                continue
            if any(variant.casefold() in text.casefold() for variant in variants):
                protected_forms.add(text)
        after = consistency.safe_replace(
            before, variants, preferred, protected_forms)
        if after != before:
            changes.append({
                "index": index,
                "uid": str(pair.get(_candidates.SEGMENT_UID_FIELD) or ""),
                "source": source,
                "before": before,
                "after": after,
                "observed": variants,
            })
        else:
            manual.append({"index": index, "source": source, "before": before,
                           "reason": "missing_preferred"})
    if not changes and not manual and not protected:
        return None
    occurrences = [
        {"index": int(row["index"]),
         "source": str(row.get("source") or pairs[int(row["index"])].get("source") or ""),
         "target": str(row.get("target") or pairs[int(row["index"])].get("target") or ""),
         "variants": [str(value) for value in row.get("variants") or []
                      if str(value or "").strip()]}
        for row in rows
    ]
    repair_id = _repair_id(
        KIND_ENTITY, str(candidate.get("id") or source_form),
        preferred, observed, "")
    finding_ids = sorted({
        str(item.get("finding_id") or item.get("id")
            or _delivery.finding_id(dict(item)) or "")
        for item in (state.get("findings") or [])
        if isinstance(item, Mapping) and item.get("type") == "entity_conflict"
        and not item.get("resolved")
        and str(item.get("source") or "") == source_form
    } - {""})
    return {
        "repair_id": repair_id,
        "kind": KIND_ENTITY,
        "entity_id": str(candidate.get("id") or ""),
        "source": source_form,
        "preferred_target": preferred,
        "observed_targets": observed,
        "usage": "",
        "segment_indexes": [row["index"] for row in changes],
        "changes": changes,
        "protected": protected,
        "manual": manual,
        "finding_ids": finding_ids,
        "occurrences": occurrences,
        "summary": f"按已确认译名「{preferred}」回修实体「{source_form}」",
    }


def _merge_unregistered_candidate(
    item: Dict[str, Any],
    candidate: Mapping[str, Any],
    state: Mapping[str, Any],
    known_forms: Sequence[str],
    known_source_forms: Any,
) -> Dict[str, Any]:
    """Add newly detected renderings/occurrences to a registered entity item."""
    preferred = str(item.get("preferred_target") or "").strip()
    if not preferred:
        return item
    proxy = dict(candidate)
    proxy["preferred_target"] = preferred
    proxy["observed_targets"] = []
    extra = _unregistered_entity_suggestion(
        proxy, state, known_forms, known_source_forms)
    if extra is None:
        return item
    covered = {
        int(row["index"]) for key in ("changes", "protected", "manual")
        for row in item.get(key) or []
        if isinstance(row, Mapping) and isinstance(row.get("index"), int)
        and not isinstance(row.get("index"), bool)}
    new_changes = [row for row in extra.get("changes") or []
                   if int(row["index"]) not in covered]
    new_protected = [row for row in extra.get("protected") or []
                     if int(row["index"]) not in covered]
    new_manual = [row for row in extra.get("manual") or []
                  if int(row["index"]) not in covered]
    if not (new_changes or new_protected or new_manual):
        return item
    observed = set(str(value) for value in item.get("observed_targets") or []
                   if str(value or "").strip())
    for change in new_changes:
        observed.update(str(value) for value in change.get("observed") or []
                        if str(value or "").strip())
    new_indexes = {
        int(row["index"]) for row in [*new_changes, *new_protected, *new_manual]}
    for row in candidate.get("rows") or []:
        if isinstance(row, Mapping) and row.get("index") in new_indexes:
            observed.update(str(value) for value in row.get("variants") or []
                            if str(value or "").strip())
    observed = sorted(
        {value for value in observed if value.casefold() != preferred.casefold()},
        key=lambda value: (value.casefold(), value))
    item["observed_targets"] = observed
    item["changes"] = sorted(
        [*(item.get("changes") or []), *new_changes],
        key=lambda row: int(row["index"]))
    item["protected"] = [*(item.get("protected") or []), *new_protected]
    item["manual"] = [*(item.get("manual") or []), *new_manual]
    item["segment_indexes"] = [
        int(row["index"]) for row in item["changes"]]
    item["occurrences"] = [
        {"index": int(row["index"]),
         "source": str(row.get("source") or ""),
         "target": str(row.get("target") or ""),
         "variants": [str(value) for value in row.get("variants") or []
                      if str(value or "").strip()]}
        for row in candidate.get("rows") or []
        if isinstance(row, Mapping) and isinstance(row.get("index"), int)
        and not isinstance(row.get("index"), bool)]
    usage = str(item.get("usage") or "")
    item["repair_id"] = _repair_id(
        KIND_ENTITY,
        str(item.get("entity_id") or item.get("source") or ""),
        preferred, observed, usage)
    return item


def _retrospective_suggestions(state: Mapping[str, Any], pairs: Sequence[Any],
                               covered: set) -> list:
    """Pending cross-batch retrospective suggestions not already covered.

    A glossary entry with findings usually already produces the wider #794
    suggestion; only suggestions whose (entry, segment) is not in that preview
    are exposed here, so the same row never appears twice.  Applying the
    suggestion through this module marks the retrospective record stale.
    """
    output = []
    for record in state.get("retrospective_suggestions") or []:
        if not isinstance(record, Mapping) \
                or str(record.get("status") or "") != "pending":
            continue
        index = record.get("segment_index")
        if not isinstance(index, int) or isinstance(index, bool) \
                or not 0 <= index < len(pairs):
            continue
        entry_id = str(record.get("entry_id") or "")
        if (entry_id, index) in covered:
            continue
        decision = _concept_cards.decision_for_keys(
            state.get("concept_decisions"),
            [_tv.casefold_key(record.get("term"))])
        if decision and decision.get("keep_variants"):
            continue
        pair = pairs[index]
        if not isinstance(pair, Mapping):
            continue
        target = str(pair.get("target") or "")
        source = str(pair.get("source") or "")
        if _protected_segment(state, index, source, target):
            continue
        exception = _decision_exception(
            decision, index, _section_for(state.get("document_profile") or {}, index))
        if exception and _terminology.term_matches(exception, target):
            continue
        proposed = str(record.get("proposed_target") or "")
        baseline = str(record.get("baseline_target") or target)
        if not proposed or proposed == target or baseline != target:
            continue
        preferred = str(record.get("preferred_target") or "")
        term = str(record.get("term") or "")
        observed = str(record.get("observed_target") or "")
        repair_id = REPAIR_PREFIX + _digest(
            "retrospective", record.get("suggestion_id") or "", target, proposed)
        output.append({
            "repair_id": repair_id,
            "kind": KIND_GLOSSARY,
            "entry_id": entry_id,
            "source": term,
            "preferred_target": preferred,
            "observed_targets": [observed] if observed else [],
            "usage": "",
            "segment_indexes": [index],
            "manual_indexes": [],
            "changes": [{
                "index": index,
                "uid": str(pair.get(_candidates.SEGMENT_UID_FIELD) or ""),
                "source": str(pair.get("source") or ""),
                "before": target,
                "after": proposed,
                "observed": [observed] if observed else [],
            }],
            "protected": [],
            "manual": [],
            "finding_ids": [],
            "summary": f"按已确认译名「{preferred}」回修术语「{term}」",
        })
    return output


def _glossary_authority_covered(entry: Mapping[str, Any],
                               entries: Sequence[Mapping[str, Any]]) -> bool:
    active = [
        item for item in entries
        if str(item.get("status") or "") in ("locked", "provisional")
        and str(item.get("preferred") or item.get("target") or "").strip()
        and str(item.get("behavior") or "translate")
        == str(entry.get("behavior") or "translate")
    ]
    entry_id = str(entry.get("id") or "")
    if entry_id and any(str(item.get("id") or "") == entry_id for item in active):
        return True
    keys = _entry_identity_forms(entry)
    if not keys:
        return False
    return any(keys & _entry_identity_forms(item) for item in active)


def _entity_authority_keys(record: Mapping[str, Any]) -> set:
    forms = [record.get("source_form"), *(record.get("aliases") or [])]
    return {str(form).strip().casefold() for form in forms
            if str(form or "").strip()}


def _combined_entities(state: Mapping[str, Any],
                       raw_records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    effective = [_entity for _entity in _book_bible.confirmed_entity_records(state)]
    output = [dict(record) for record in effective]
    if not output:
        return [dict(record) for record in raw_records]
    covered_keys = {record_usage(record): _entity_authority_keys(record)
                    for record in effective}
    # Two effective records of the same usage may exist; merge their key sets.
    for record in effective:
        usage = record_usage(record)
        covered_keys.setdefault(usage, set())
        covered_keys[usage] |= _entity_authority_keys(record)
    for record in raw_records:
        if str(record.get("status") or "") == "rejected":
            continue
        raw_forms = _entity_authority_keys(record)
        if raw_forms & covered_keys.get(record_usage(record), set()):
            continue
        output.append(dict(record))
    return output


def suggestions(state: Optional[Mapping[str, Any]]) -> list:
    """Return current, read-only targeted repair suggestions, stably ordered."""
    state = state if isinstance(state, Mapping) else {}
    pairs = state.get("pairs") or []
    if not pairs:
        return []
    entries = _entries(state)
    for entry in _book_bible.confirmed_glossary_entries(state):
        if not _glossary_authority_covered(entry, entries):
            entries.append(dict(entry))
    known_forms = consistency.collect_known_forms(state)
    known_source_forms = consistency.collect_known_source_forms(state)
    output = []
    for entry in entries:
        item = _glossary_suggestion(entry, state, entries, known_forms, known_source_forms)
        if item is not None:
            output.append(item)
    for form in _book_bible.known_target_forms(state):
        if form and form.casefold() not in {item.casefold() for item in known_forms}:
            known_forms.append(form)
    decisions = state.get("concept_decisions")
    registry_records = EntityRegistry(state.get("entity_registry") or []).records
    registry_records = _combined_entities(state, registry_records)
    for record in registry_records:
        item = _entity_suggestion(record, state, decisions, known_forms,
                                  known_source_forms, registry_records)
        if item is not None:
            output.append(item)
    existing_entity_items = {
        str(item.get("source") or "").casefold(): item
        for item in output if item.get("kind") == KIND_ENTITY}
    for candidate in consistency.unregistered_name_conflicts(state):
        source_key = str(candidate.get("source_form") or "").casefold()
        existing = existing_entity_items.get(source_key)
        if existing is not None:
            _merge_unregistered_candidate(
                existing, candidate, state, known_forms, known_source_forms)
            continue
        item = _unregistered_entity_suggestion(
            candidate, state, known_forms, known_source_forms)
        if item is not None:
            output.append(item)
            existing_entity_items[str(item.get("source") or "").casefold()] = item
    covered = {
        (str(item.get("entry_id") or ""), int(change["index"]))
        for item in output
        for change in item.get("changes") or []
        if isinstance(change, Mapping) and isinstance(change.get("index"), int)
    }
    output.extend(_retrospective_suggestions(state, pairs, covered))
    output.sort(key=lambda item: (
        str(item.get("source") or "").casefold(),
        str(item.get("usage") or ""),
        str(item.get("preferred_target") or "").casefold(),
        str(item.get("repair_id") or ""),
    ))
    return output


def find(state: Optional[Mapping[str, Any]], repair_id: str) -> Optional[Dict[str, Any]]:
    wanted = str(repair_id or "")
    return next((item for item in suggestions(state)
                 if item.get("repair_id") == wanted), None)


def preview(state: Optional[Mapping[str, Any]], repair_id: str) -> Dict[str, Any]:
    item = find(state, repair_id)
    if item is None:
        raise ValueError("该一致性回修建议已变化，请重新检查冲突")
    return item
