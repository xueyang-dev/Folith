"""Review current entity spellings and preview narrowly scoped human repairs."""
import re
from difflib import SequenceMatcher
from collections import Counter, defaultdict
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from . import entity_exceptions
from . import terminology


_SPELLING_OUTER_PAIRS = (("《", "》"), ("“", "”"), ('"', '"'), ("「", "」"), ("『", "』"))


def spelling(value):
    """Strip whitespace and matching outer quote/title wrappers without breaking interior pairs."""
    text = str(value or '').strip()
    while text:
        unwrapped = False
        for left, right in _SPELLING_OUTER_PAIRS:
            if text.startswith(left) and text.endswith(right) and len(text) >= len(left) + len(right):
                inner = text[len(left):-len(right)]
                if left == right or inner.count(left) == inner.count(right):
                    text = inner.strip()
                    unwrapped = True
                    break
        if not unwrapped:
            break
    return text


def _record_usage(record):
    """Referent type derived from the existing record fields (issue #866)."""
    from . import entity_registry
    return entity_registry.record_usage(record)


def _is_work_title_record(record):
    return _record_usage(record) == terminology.USAGE_WORK_TITLE


def _record_source_keys(record):
    forms = [record.get("source_form"), *(record.get("aliases") or [])]
    return {spelling(form).casefold() for form in forms if spelling(form)}


def _usages_by_source_key(records):
    """``{source key: usages}`` over the records a sibling check may look at."""
    index = {}
    for record in records or ():
        if record.get("status") == "rejected":
            continue
        usage = _record_usage(record)
        for key in _record_source_keys(record):
            index.setdefault(key, set()).add(usage)
    return index


def _sibling_usage(record, usages_by_key):
    """Title-vs-plain usage only when the same source form has both senses (#866)."""
    keys = _record_source_keys(record)
    if not keys:
        return None
    usages = {_record_usage(record)}
    for key in keys:
        usages |= usages_by_key.get(key, set())
    if len(usages) < 2:
        return None
    return _record_usage(record)


def _strip_outer_title_marks(value):
    text = str(value or '').strip()
    for left, right in (("《", "》"), ("〈", "〉"), ("『", "』")):
        if text.startswith(left) and text.endswith(right) and len(text) >= len(left) + len(right):
            return text[len(left):-len(right)].strip()
    return text


def _title_replacement(record, target):
    target_text = str(target or '').strip()
    inner = spelling(target_text)
    if _is_work_title_record(record):
        if terminology.has_title_marks(target_text):
            return target_text
        from . import entity_registry
        return entity_registry._wrap_title_target(inner, record)
    return _strip_outer_title_marks(target_text) if terminology.has_title_marks(target_text) else target_text


def _enclosing_title_form(text, start, end):
    for left, right in (("《", "》"), ("〈", "〉"), ("『", "』")):
        left_pos = text.rfind(left, 0, start)
        if left_pos < 0:
            continue
        right_pos = text.find(right, end)
        if right_pos < 0:
            continue
        inner = text[left_pos + 1:right_pos]
        if left in inner or right in inner:
            continue
        return text[left_pos:right_pos + 1]
    return ""


def _variant_pattern(variant):
    return re.compile(
        (r'(?<![A-Za-z0-9])' if variant[0].isascii() and variant[0].isalnum() else '')
        + re.escape(variant)
        + (r'(?![A-Za-z0-9])' if variant[-1].isascii() and variant[-1].isalnum() else ''),
        re.IGNORECASE)


def _all_variant_occurrences_title_marked(text, variant):
    """True when every occurrence of *variant* in *text* is inside title marks."""
    if not variant or not text:
        return False
    found = False
    for match in _variant_pattern(variant).finditer(text):
        found = True
        if not (terminology.title_marked_span(text, match.start(), match.end())
                or _enclosing_title_form(text, match.start(), match.end())):
            return False
    return found


def _variant_has_unmarked_occurrence(text, variant):
    if not variant or not text:
        return False
    return any(
        not (terminology.title_marked_span(text, match.start(), match.end())
             or _enclosing_title_form(text, match.start(), match.end()))
        for match in _variant_pattern(variant).finditer(text))


#: 只差一个指示词 / 量词的两种写法是同一个译名（「熊」与「那头熊」、"Bear" 与 "the Bear"）。
_DETERMINERS = tuple(sorted(
    {'这', '那', '该', '此'} | {d + m for d in ('这', '那', '一') for m in
                              ('个', '位', '名', '头', '只', '条', '匹', '本', '座', '家', '种')},
    key=len, reverse=True))
_ENGLISH_ARTICLES = ('the ', 'a ', 'an ')
#: 中文名称后的括注（原文/拼音注释），不当作保留了源文原形的译法变体。
#: 允许中文与左括号之间隔着闭合引号/书名号（如“潮汐化”（tidalization）、
#: 《清晨的小船》（La Barque au Matin）），仅保护括号部分本身。
_CHINESE_PAREN_RE = re.compile(
    r'(?<=[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])(?:[！？!?](?=[”’」』》〉]))?[”’」』》〉"\']*\s*'
    r'(?P<paren>[（(][^（()）]*[）)])')

_QUOTE_PAIRS = (("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』"), ("《", "》"))


def has_unbalanced_quotes(value) -> bool:
    """True when *value* contains unbalanced paired quotes or an odd ASCII ``"``."""
    text = str(value or "")
    if not text:
        return False
    for left, right in _QUOTE_PAIRS:
        if text.count(left) != text.count(right):
            return True
    if text.count('"') % 2 != 0:
        return True
    return False


def _distinct_variants(variants):
    """去掉"另一个写法加了指示词"的写法：它们不是两种译名，只是语境里多了一个限定词。"""
    kept = set(variants)
    for value in variants:
        for other in variants:
            if other == value or not other:
                continue
            if (any(value == prefix + other for prefix in _DETERMINERS)
                    or any(value == prefix + other for prefix in _ENGLISH_ARTICLES)):
                kept.discard(value)
                break
    return kept


def is_common_noun(source):
    """拉丁字母写成、又没有一个大写字母的"实体"是普通名词（"the bear"），不是专名。

    模型偶尔把故事里反复出现的普通名词标成 ``named_object``；专名在英文、法文、
    西文等语言里总有大写（"the Shire"、"Ella"），所以只按这一条判断，不猜词表。
    中日韩等不分大小写的原文不受影响。调用方（``findings``）只在记录既不是
    人工确认的概念、也没有多种译法时才按普通名词跳过（#865）。
    """
    text = str(source or '')
    letters = [char for char in text if char.isalpha() and char.isascii()]
    return bool(letters) and len(letters) == sum(char.isalpha() for char in text) \
        and not any(char.isupper() for char in letters)


def variant_pattern(variants):
    alternatives = []
    for value in sorted(set(variants), key=len, reverse=True):
        if not value:
            continue
        left = r'(?<![A-Za-z0-9])' if value[0].isascii() and value[0].isalnum() else ''
        right = r'(?![A-Za-z0-9])' if value[-1].isascii() and value[-1].isalnum() else ''
        alternatives.append(left + re.escape(value) + right)
    return re.compile('|'.join(alternatives), re.IGNORECASE) if alternatives else None


def collect_known_forms(state):
    """Collect all known entity and glossary forms from *state* (once per operation).

    Returns a list of stripped, non-empty strings: entity registry preferred
    targets, all observation targets, and glossary preferred/target values.
    Call once before the per-segment loop; pass the result as *known_forms* to
    :func:`preview`, :func:`change_snippets`, ``safe_replace``, and the
    corresponding functions in ``term_revision`` and ``concept_revision``.
    """
    seen: set = set()
    result: list = []
    for rec in (state or {}).get("entity_registry") or []:
        pref = spelling(rec.get("preferred_target"))
        if pref and pref not in seen:
            seen.add(pref)
            result.append(pref)
        for obs in rec.get("observations") or []:
            obs_t = spelling(obs.get("target"))
            if obs_t and obs_t not in seen:
                seen.add(obs_t)
                result.append(obs_t)
    for entry in (state or {}).get("glossary") or []:
        g = spelling(entry.get("preferred") or entry.get("target"))
        if g and g not in seen:
            seen.add(g)
            result.append(g)
    return result


def collect_known_source_forms(state):
    """Index registered sources and aliases with their targets and scope.

    A segment can mention both a short name and a compound. The translation
    of the compound belongs to it even if also recorded for the short name.
    """
    result = {}
    sections = ((state or {}).get("document_profile") or {}).get("sections")

    def add(sources, targets, entry):
        for raw in sources:
            form = spelling(raw)
            if form:
                result.setdefault(form, []).append((targets, entry, sections))

    for rec in (state or {}).get("entity_registry") or []:
        if rec.get("status") == "rejected":
            continue
        targets = {spelling(rec.get("preferred_target"))}
        targets.update(spelling(obs.get("target")) for obs in rec.get("observations") or [])
        targets.discard("")
        add([rec.get("source_form"), *(rec.get("aliases") or [])], targets, None)
    for entry in (state or {}).get("glossary") or []:
        if entry.get("status") != "rejected":
            target = spelling(entry.get("preferred") or entry.get("target"))
            add([entry.get("source"), *(entry.get("source_aliases") or [])], {target}, entry)
    return result


def safe_replace(text, variants_to_replace, replacement, protected_forms=()):
    """Replace variant forms in *text*, protecting longer known forms from mutation.

    Protected forms are matched with priority (longest first) and copied through
    unchanged.  This prevents e.g. replacing 耶鲁 inside 耶鲁大学 when the
    replacement target IS 耶鲁大学 — the target itself must always be passed as a
    protected form.

    Callers that have access to the full entity registry should also pass other
    entities' known forms that contain any of the variants as a proper substring
    (e.g. 艾米莉娜 when unifying 艾米莉 → 艾米丽), so those forms are preserved.

    A caller with no task context must still pass the target form itself:
    ``safe_replace(text, [old], new, [new])`` — the function never crashes
    when ``protected_forms`` is empty, but may then produce the same corruption
    the old bare-regex path produced.

    Known limit: an UNREGISTERED longer word that happens to start with a variant
    (e.g. 纽约城市规划 when replacing 纽约城 → 纽约市) cannot be detected and
    will still be corrupted.  See test_known_limit_unregistered_longer_word.

    ASCII word-boundary behaviour and case-insensitive matching are unchanged.
    Replacement is idempotent when the target is included in protected_forms.
    """
    replace = [v for v in (variants_to_replace or ()) if v]
    protected = [f for f in (protected_forms or ()) if f]
    if not replace:
        return text

    protected_casefolded = {f.casefold() for f in protected}

    # Build combined list: protected forms first so they win same-length ties
    # when Python's stable sort is applied by descending length.
    combined = [(f, True) for f in protected] + [(v, False) for v in replace]
    combined_sorted = sorted(combined, key=lambda x: len(x[0]), reverse=True)

    # Deduplicate by casefold, keeping the first occurrence (protected before
    # replace at the same length).
    seen_cf: set = set()
    unique: list = []
    for form, is_prot in combined_sorted:
        cf = form.casefold()
        if cf not in seen_cf:
            seen_cf.add(cf)
            unique.append(form)

    alternatives = []
    for value in unique:
        left = r'(?<![A-Za-z0-9])' if value[0].isascii() and value[0].isalnum() else ''
        right = r'(?![A-Za-z0-9])' if value[-1].isascii() and value[-1].isalnum() else ''
        alternatives.append(left + re.escape(value) + right)

    if not alternatives:
        return text

    pattern = re.compile('|'.join(alternatives), re.IGNORECASE)

    def replacer(m):
        matched = m.group()
        if matched.casefold() in protected_casefolded:
            return matched  # protected form: copy through unchanged
        return replacement

    return pattern.sub(replacer, text)


def _safe_replace_with_spans(text, variants_to_replace, replacement, protected_forms=()):
    """Like :func:`safe_replace` but also returns replacement spans in the
    original text as a list of ``(start, end, original_matched)`` tuples.

    Positions refer to the *original* text; callers use them to build context
    snippets without re-scanning the replaced string.
    """
    replace = [v for v in (variants_to_replace or ()) if v]
    protected = [f for f in (protected_forms or ()) if f]
    if not replace:
        return text, []

    protected_casefolded = {f.casefold() for f in protected}

    combined = [(f, True) for f in protected] + [(v, False) for v in replace]
    combined_sorted = sorted(combined, key=lambda x: len(x[0]), reverse=True)

    seen_cf: set = set()
    unique: list = []
    for form, _ in combined_sorted:
        cf = form.casefold()
        if cf not in seen_cf:
            seen_cf.add(cf)
            unique.append(form)

    alternatives = []
    for value in unique:
        left = r'(?<![A-Za-z0-9])' if value[0].isascii() and value[0].isalnum() else ''
        right = r'(?![A-Za-z0-9])' if value[-1].isascii() and value[-1].isalnum() else ''
        alternatives.append(left + re.escape(value) + right)

    if not alternatives:
        return text, []

    pattern = re.compile('|'.join(alternatives), re.IGNORECASE)
    spans: list = []

    def replacer(m):
        matched = m.group()
        if matched.casefold() in protected_casefolded:
            return matched
        spans.append((m.start(), m.end(), matched))
        return replacement

    result = pattern.sub(replacer, text)
    return result, spans


@lru_cache(maxsize=16384)
def _prefilter_fold(value):
    """Fold terms and text alike; re.IGNORECASE matches İ and ı against "i".

    Cached: every registry record scans the same segments of the book.
    """
    return terminology.normalize_match_text(value).replace("İ", "i").replace("ı", "i").casefold()


def _literal_source_specs(sources):
    """Cheap literal candidates for a source-term match (necessary condition only).

    ``term_matches`` compiles and searches a morphology pattern per source and
    segment.  Before paying for that, each source keeps the literal forms any
    real match must contain: CJK terms are matched verbatim, while Latin terms
    use the same controlled surface forms as the morphology pattern, folded for
    case-insensitive comparison.  Characters whose case folding is not a simple
    one-to-one mapping disable the shortcut for that source so the result cannot
    drift from :func:`terminology.term_matches`.
    """
    specs = []
    for source in sources:
        term = str(source or "").strip()
        if not term:
            continue
        if terminology._CJK_RE.search(term):
            specs.append(("exact", term, ()))
            continue
        forms = terminology.morphological_source_forms(term)
        if not forms or any(len(ch.casefold()) != 1 or ch.lower() != ch.casefold()
                            for form in forms for ch in form):
            specs.append(("any", term, ()))
            continue
        specs.append(("folded", term, tuple(dict.fromkeys(
            _prefilter_fold(form) for form in forms if form))))
    return tuple(specs)


def _literal_source_hit(specs, source_text):
    """True when a source spec may match *source_text* (cheap literal prefilter)."""
    if not specs or not source_text:
        return False
    folded = None
    for mode, term, forms in specs:
        if mode == "exact":
            if term in source_text:
                return True
        elif mode == "any":
            return True
        else:
            if folded is None:
                folded = _prefilter_fold(source_text)
            for form in forms:
                if form in folded:
                    return True
    return False


def _longer_source_forms(sources, known_source_forms):
    """Strictly longer registered source forms that contain any of *sources*."""
    if not known_source_forms:
        return ()
    norm_sources = {
        terminology.normalize_match_text(spelling(s)).casefold()
        for s in sources if spelling(s)
    }
    norm_sources.discard("")
    if not norm_sources:
        return ()
    out = []
    seen = set()
    for raw in known_source_forms:
        form = spelling(raw)
        norm = terminology.normalize_match_text(form).casefold()
        if not form or norm in seen or norm in norm_sources:
            continue
        if any(len(norm) > len(src) and src in norm for src in norm_sources):
            seen.add(norm)
            out.append(form)
    return tuple(out)


def _spans_all_covered(inner_spans, outer_spans) -> bool:
    return bool(inner_spans) and all(
        any(os_ <= s and e <= oe and (oe - os_) > (e - s)
            for os_, oe in outer_spans)
        for s, e in inner_spans)


def current_occurrences(record, pairs, *, include_exceptions=True, known_forms=(),
                        known_source_forms=(), full_scan=True, usage=None):
    """Occurrences of known target spellings and the kept source form (#865).

    Translation variants come from observations, the preferred target, and the
    source form / aliases themselves: when a translation leaves the source form
    untranslated it is a variant too (any length, exact token match).  By
    default every source-matching segment is scanned, not just recorded
    occurrences, so a variant in a later/unrecorded segment is still found.
    Repair previews keep the narrower #522 scope for undecided records so an
    unreviewed segment is never rewritten without being shown.
    """
    variants = {spelling(item.get('target')) for item in record.get('observations') or []}
    variants.add(spelling(record.get('preferred_target')))
    sources = [record.get('source_form') or '', *(record.get('aliases') or [])]
    for source in sources:
        form = spelling(source)
        if form:
            variants.add(form)
    pattern = variant_pattern(variants)
    if pattern is None:
        return []
    rows = []
    if full_scan:
        indexes = range(len(pairs))
    else:
        recorded_indexes = set(record.get('occurrences') or []) | {
            item.get('segment_id') for item in record.get('observations') or []}
        recorded_indexes.add(record.get('first_seen_segment'))
        indexes = sorted(index for index in recorded_indexes
                         if isinstance(index, int) and not isinstance(index, bool)
                         and 0 <= index < len(pairs))
        if not indexes:
            indexes = range(len(pairs))
    excused_by_segment = (entity_exceptions.exception_index(
        record, pairs=pairs, known_forms=known_forms)
        if include_exceptions else {})
    work_title = _is_work_title_record(record)
    usage_kind = terminology._usage_kind(usage)
    if usage_kind is None and work_title:
        usage_kind = terminology.USAGE_WORK_TITLE
    active_sources = tuple(source for source in sources if source)
    source_specs = _literal_source_specs(active_sources)
    longer_sources = _longer_source_forms(active_sources, known_source_forms)
    # Distinguish a quoted morpheme from an organisation acronym.
    name = active_sources[0] if len(active_sources) == 1 else ""
    morpheme = None
    if (record.get("entity_type") == "organization" and name.isupper()
            and name.isascii() and name.isalpha() and len(name) <= 5):
        morpheme = re.compile(r"""(?i:\b(?:preﬁx|prefix|suffix|word|pronoun)\s+)[‘“"']"""
                              + re.escape(name.lower()) + r"""[’”"']""")
    for index in indexes:
        pair = pairs[index]
        if pair.get('excluded'):
            continue
        source_text = pair.get('source') or ''
        if morpheme:
            source_text = morpheme.sub(" ", source_text)
        if not _literal_source_hit(source_specs, source_text):
            continue
        source_spans = []
        for source in active_sources:
            source_spans.extend(terminology.term_spans(
                source, source_text, usage=usage_kind))
        if not source_spans:
            continue
        if longer_sources:
            outer_src_spans = []
            compound_targets = set()
            for lf in longer_sources:
                spans = terminology.term_spans(lf, source_text)
                if not spans:
                    continue
                if isinstance(known_source_forms, Mapping):
                    active = [targets for targets, entry, sections in known_source_forms[lf]
                              if entry is None or terminology._entry_scope_allows(entry, index, sections)]
                    if not active:
                        continue
                    compound_targets.update(*active)
                outer_src_spans.extend(spans)
            if outer_src_spans and _spans_all_covered(source_spans, outer_src_spans):
                continue
        target = pair.get('target') or ''
        protected_spans = entity_exceptions.spans(
            target, excused_by_segment.get(index, ()))
        protected_spans += [
            (match.start("paren"), match.end("paren"))
            for match in _CHINESE_PAREN_RE.finditer(target)]
        if longer_sources:
            for lf in longer_sources:
                protected_spans.extend(terminology.term_spans(lf, target))
            # A noisy observation can record the entire compound as a variant
            # of the short name. Only protect it where both sources occur.
            for form in compound_targets:
                if any(v and len(v) < len(form) and v.casefold() in form.casefold()
                       for v in variants):
                    protected_spans.extend(m.span() for m in _variant_pattern(form).finditer(target))
        matched = []
        for match in pattern.finditer(target):
            if any(start <= match.start() and match.end() <= end
                   for start, end in protected_spans):
                continue
            if usage_kind == terminology.USAGE_PLAIN and (
                    terminology.title_marked_span(target, match.start(), match.end())
                    or _enclosing_title_form(target, match.start(), match.end())):
                continue
            if match.group() not in matched:
                matched.append(match.group())
        if matched:
            rows.append({'index': index, 'source': source_text,
                         'target': target, 'variants': matched,
                         'readonly': bool(pair.get('readonly'))})
    return rows


def _contextual_decision_findings(record, pairs, decision, *,
                                  resolver=None, document_profile=None):
    """Read-only contextual split check for one registry record.

    Legal context-guided variants produce no finding.  A wrong *registered*
    variant is actionable; an unregistered rendering is only an informational
    hint.  Ambiguous/absent context cues are never reported as errors.
    """
    from . import contextual_terms

    forms = [
        str(form or "").strip()
        for form in [record.get("source_form"), *(record.get("aliases") or [])]
        if str(form or "").strip()
    ]
    if not forms:
        return []
    decision_entry = {
        "id": record.get("id") or "",
        "source": record.get("source_form") or "",
        "source_aliases": list(record.get("aliases") or []),
    }
    conflicts = {}
    unregistered = []
    for index, pair in enumerate(pairs or []):
        if not isinstance(pair, Mapping):
            continue
        source = str(pair.get("source") or "")
        target = str(pair.get("target") or "")
        if not target.strip():
            continue
        if not any(terminology.term_matches(form, source) for form in forms):
            continue
        section_id = str(pair.get("section_id") or "").strip()
        if not section_id:
            section_id = terminology._section_id_for_segment(
                document_profile, None, index)
        segment_decision = decision
        if resolver is not None:
            resolved = resolver.for_entry(
                decision_entry, segment_id=index, section_id=section_id)
            if resolved is not None:
                segment_decision = resolved
        check = contextual_terms.check_segment(
            segment_decision, source, target, segment_id=index)
        if check["status"] == "conflicts" and not check.get("unregistered"):
            row = {
                "index": index, "source": source, "target": target,
                "variants": list(check.get("matched_targets") or []),
                "readonly": bool(pair.get("readonly")),
            }
            conflicts.setdefault(
                str(check.get("variant") or record.get("preferred_target") or ""),
                []).append(row)
        if check.get("unregistered"):
            unregistered.append({
                "index": index, "source": source, "target": "",
                "variants": [],
                "readonly": bool(pair.get("readonly")),
            })
    output = []
    card_id = str(decision.get("card_id") or "")
    for expected, rows in sorted(conflicts.items()):
        indexes = [row["index"] for row in rows]
        observed = sorted({variant for row in rows for variant in row["variants"]})
        finding = {
            "type": "entity_conflict", "severity": "actionable",
            "category": "terminology_consistency",
            "kind": "contextual_variant_mismatch",
            "source": record["source_form"],
            "reason": f"实体「{record['source_form']}」在当前语境下应使用「{expected}」",
            "preferred_target": expected,
            "observed_targets": observed,
            "segment_indexes": indexes,
            "segment_index": indexes[0], "segment_id": indexes[0],
            "detector": "Entity Registry QA", "occurrences": rows,
        }
        if card_id:
            finding["concept_card_id"] = card_id
        output.append(finding)
    if unregistered:
        indexes = [row["index"] for row in unregistered]
        finding = {
            "type": "entity_conflict", "severity": "informational",
            "category": "terminology_consistency",
            "kind": "contextual_variant_unregistered",
            "source": record["source_form"],
            "reason": contextual_terms.UNREGISTERED_HINT,
            "preferred_target": "",
            "observed_targets": [],
            "target_span": None,
            "segment_indexes": indexes,
            "segment_index": indexes[0], "segment_id": indexes[0],
            "detector": "Entity Registry QA", "occurrences": unregistered,
        }
        if card_id:
            finding["concept_card_id"] = card_id
        output.append(finding)
    return output

def findings(records, pairs, concept_decisions=None, known_forms=(), usage=None,
             *, document_profile=None, sections=None, known_source_forms=()):
    """产出 entity_conflict。

    ``concept_decisions``（issue #96）可选：记录所属概念已有决策时（按
    member_keys 交集匹配，含人工跨记录断言的概念），finding 附
    ``concept_card_id`` + ``inherited_preferred``（继承而非新矛盾卡）；变体
    已全部符合决策译名（或概念被 keep_variants 决策保留）时不再产出。
    缺省行为与历史完全一致。
    """
    concept_of = None
    if concept_decisions:
        from . import concept_cards as _cc
        from . import terminology_variants as _tv

        def concept_of(record):
            keys = [_tv.casefold_key(record.get('source_form'))]
            keys += [_tv.casefold_key(alias) for alias in record.get('aliases') or []]
            return _cc.decision_for_keys(concept_decisions, keys)
    profile = document_profile
    if profile is None and sections is not None:
        profile = {"sections": list(sections)}
    resolver = terminology._concept_input(concept_decisions) \
        if concept_decisions else None
    known_forms = list(known_forms or ())
    source_targets = collect_known_source_forms({"entity_registry": records})
    for form in known_source_forms or ():
        entries = source_targets.setdefault(form, [])
        if isinstance(known_source_forms, Mapping):
            entries.extend(known_source_forms[form])
        else:
            entries.append(((), None, None))
    for candidate in records:
        for value in [candidate.get('preferred_target')] + [
                item.get('target') for item in candidate.get('observations') or []]:
            text = spelling(value)
            if text and text not in known_forms:
                known_forms.append(text)
    usages_by_key = _usages_by_source_key(records) if usage is None else {}
    output = []
    for record in records:
        if record.get('status') == 'rejected':
            continue
        decision = concept_of(record) if concept_of else None
        if decision and decision.get('keep_variants'):
            if decision.get('contextual_variants'):
                output.extend(_contextual_decision_findings(
                    record, pairs, decision, resolver=resolver,
                    document_profile=profile))
            continue  # 文字游戏/多义/各自符合语境：概念级“保持原样”
        record_usage = usage if usage is not None else _sibling_usage(record, usages_by_key)
        rows = current_occurrences(record, pairs, known_forms=known_forms,
                                   known_source_forms=source_targets,
                                   usage=record_usage)
        variants = _distinct_variants(
            {spelling(value).casefold() for row in rows for value in row['variants']})
        source_forms = {
            spelling(value).casefold()
            for value in [record.get('source_form'), *(record.get('aliases') or [])]
            if spelling(value)
        }
        translations = {
            spelling(value).casefold()
            for value in [record.get('preferred_target')]
            + [item.get('target') for item in record.get('observations') or []]
            if spelling(value)
        } - source_forms
        status = str(record.get('status') or '')
        provenance = str(record.get('provenance') or '')
        human_confirmed = (
            status in {'locked', 'human_accepted'}
            or provenance in {'human_locked', 'human_accepted'})
        common_noun = is_common_noun(record.get('source_form'))
        # A lowercase Latin form is only a common noun when it is neither a
        # human-confirmed concept nor attested with multiple translations (#865).
        if not human_confirmed and decision is None and common_noun \
                and len(variants) < 2:
            continue
        preferred = spelling(record.get('preferred_target')).casefold()
        accepted = {spelling(value).casefold() for value in record.get('accepted_variants') or []}
        confirmed_mismatch = human_confirmed and bool(
            variants - accepted - {preferred})
        # A known proper name whose non-source translation exists elsewhere
        # (registry preferred/observations) must be actionable even when this
        # task slice keeps only the source spelling (#865).
        source_kept_known = (
            not common_noun
            and str(record.get('behavior') or '') != 'preserve'
            and bool(variants & source_forms)
            and bool(translations))
        decided = spelling((decision or {}).get('preferred_target')).casefold()
        if decided:
            exceptions = {e['scope']: spelling(e['target']).casefold()
                          for e in decision.get('exceptions') or []}
            rows = [row for row in rows
                    if {spelling(v).casefold() for v in row['variants']} -
                    accepted - {exceptions.get(f"segment:{row['index']}", decided)}]
            if not rows:
                continue
            variants = _distinct_variants(
                {spelling(v).casefold() for row in rows for v in row['variants']})
        elif variants <= accepted or (
                len(variants) < 2
                and not confirmed_mismatch
                and not source_kept_known):
            continue
        indexes = [row['index'] for row in rows]
        finding = {
            'type': 'entity_conflict', 'severity': 'actionable',
            'category': 'terminology_consistency', 'source': record['source_form'],
            'reason': f"实体「{record['source_form']}」的当前译名需要确认",
            'preferred_target': record.get('preferred_target'),
            'observed_targets': sorted(variants), 'segment_indexes': indexes,
            'segment_index': indexes[0], 'segment_id': indexes[0],
            'detector': 'Entity Registry QA', 'occurrences': rows,
        }
        if decision and decision.get('preferred_target'):
            finding['concept_card_id'] = decision.get('card_id')
            finding['inherited_preferred'] = decision.get('preferred_target')
        output.append(finding)
    return output


def _marked_forms(text, variants):
    forms = set()
    for variant in variants:
        if not variant or not text:
            continue
        for match in _variant_pattern(variant).finditer(text):
            marked = _enclosing_title_form(text, match.start(), match.end())
            if marked:
                forms.add(marked)
    return forms


def _variants_to_replace(row, target_sp, replacement, work_title):
    result = []
    replacement_marked = terminology.has_title_marks(replacement)
    for variant in row['variants']:
        if not work_title \
                and not _variant_has_unmarked_occurrence(row['target'], variant):
            continue
        if work_title:
            # Replace the whole title-marked spelling (《诗篇》 → 《诗歌》) as
            # well as any unmarked occurrence, instead of doubling or
            # protecting the wrong work title.
            marked = _marked_forms(row['target'], [variant])
            if replacement_marked:
                result.extend(sorted(marked, key=len, reverse=True))
            if _variant_has_unmarked_occurrence(row['target'], variant):
                result.append(variant)
            continue
        if spelling(variant).casefold() != target_sp.casefold():
            result.append(variant)
            continue
    return result


def preview(record, pairs, target, known_forms=(), *, full_scan=None,
            known_source_forms=(), usage=None):
    """Preview entity-name repairs for *record* across *pairs*.

    *target* is the confirmed translation; *known_forms* is an optional sequence
    of additional entity forms from the same task (other entities' preferred
    targets, observed targets, glossary entries) that the caller supplies so
    longer forms containing a variant are protected from corruption.  When
    *known_forms* is omitted the target itself is still protected, which handles
    the common suffix-of-target case (e.g. 耶鲁 inside 耶鲁大学).  Callers that
    hold the full entity registry should supply it.

    Returns ``[{'index', 'source', 'before', 'after'}, ...]``.  Count equals
    actual changes: a segment is included only when the replacement makes a
    visible difference (same logic as the replacement, so "改 N 段" is correct).
    ``full_scan`` overrides the historical narrow scope for undecided records;
    a read-only consistency pass uses the whole book.
    """
    target_sp = spelling(target)
    if not target_sp:
        raise ValueError('请填写确认后的实体译名')
    replacement = _title_replacement(record, target)
    work_title = _is_work_title_record(record)
    scan_all = record.get('status') == 'locked' if full_scan is None else bool(full_scan)
    # Base protected set: target always protected + caller-supplied extras that
    # contain at least one variant as a proper substring.
    changes = []
    for row in current_occurrences(
            record, pairs, known_forms=known_forms,
            known_source_forms=known_source_forms,
            full_scan=scan_all, usage=usage):
        variants_to_replace = _variants_to_replace(
            row, target_sp, replacement, work_title)
        if not variants_to_replace:
            continue
        variants_cf = {v.casefold() for v in variants_to_replace}
        marked = set() if work_title else _marked_forms(row['target'], row['variants'])
        protected = {replacement} | marked
        for form in (*(known_forms or ()), *(known_source_forms or ())):
            form_sp = spelling(form)
            if (form_sp
                    and form_sp.casefold() not in variants_cf
                    and any(v.casefold() in form_sp.casefold()
                            and v.casefold() != form_sp.casefold()
                            for v in variants_to_replace)):
                protected.add(form_sp)
        after = safe_replace(row['target'], variants_to_replace,
                             replacement, protected)
        if after != row['target']:
            changes.append({'index': row['index'], 'source': row['source'],
                            'before': row['target'], 'after': after,
                            'readonly': bool(row.get('readonly'))})
    return changes


def change_snippets(record, pairs, target, known_forms=(), *,
                    known_source_forms=(), usage=None):
    """Return per-occurrence change details with surrounding context.

    Pure function; no UI changes in this commit.

    Each item:
    ``{'segment_index': int, 'old_snippet': str, 'new_snippet': str}``

    Snippets include up to 20 characters of leading context and 40 of trailing
    context around the replaced span in the original text.  Multiple occurrences
    in the same segment produce separate items.

    Callers that have the full entity registry should pass *known_forms* (same
    semantics as :func:`preview`) so protected forms are excluded from the span
    list in the same way they are excluded from the replacement.
    """
    target_sp = spelling(target)
    if not target_sp:
        return []
    replacement = _title_replacement(record, target)
    work_title = _is_work_title_record(record)
    result = []
    for row in current_occurrences(
            record, pairs, known_forms=known_forms,
            known_source_forms=known_source_forms,
            full_scan=record.get('status') == 'locked', usage=usage):
        variants_to_replace = _variants_to_replace(
            row, target_sp, replacement, work_title)
        if not variants_to_replace:
            continue
        variants_cf2 = {v.casefold() for v in variants_to_replace}
        marked = set() if work_title else _marked_forms(row['target'], row['variants'])
        protected = {replacement} | marked
        for form in (*(known_forms or ()), *(known_source_forms or ())):
            form_sp = spelling(form)
            if (form_sp
                    and form_sp.casefold() not in variants_cf2
                    and any(v.casefold() in form_sp.casefold()
                            and v.casefold() != form_sp.casefold()
                            for v in variants_to_replace)):
                protected.add(form_sp)
        text = row['target']
        _, spans = _safe_replace_with_spans(
            text, variants_to_replace, replacement, protected)
        for start, end, _original in spans:
            ctx_start = max(0, start - 20)
            ctx_end = min(len(text), end + 40)
            result.append({
                'segment_index': row['index'],
                'old_snippet': text[ctx_start:ctx_end],
                'new_snippet': text[ctx_start:start] + replacement + text[end:ctx_end],
            })
    return result


#: Deterministic scan for names that were never registered in the glossary or
#: entity registry but are rendered inconsistently in the translation.
_NAME_TOKEN_RE = re.compile(
    r"[A-ZÀ-ÖØ-ÞА-ЯЁ][A-Za-zÀ-ÖØ-öø-ÿА-Яа-яЁё'’\-]*")
_CYRILLIC_TOKEN_RE = re.compile(r"^[А-Яа-яЁё'’\-]+$")
_CYRILLIC_ENDINGS = (
    "ого", "его", "ому", "ему", "ыми", "ими", "ями", "ами", "ой", "ей",
    "ую", "юю", "ая", "яя", "ое", "ее", "ые", "ие", "ам", "ям", "ах", "ях",
    "ом", "ем", "у", "ю", "а", "я", "ы", "и", "е", "о",
)
_HAN_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_TARGET_TITLE_RE = re.compile(
    r"(?:先生|女士|小姐|太太|夫人|老师|医生|教授|王子|公主|陛下|阁下|"
    r"大人|老爷|少爷|姑娘)")
_NAME_LEADER_WORDS = frozenset(
    "the a an mr mrs ms miss dr prof sir madam lady lord capt col gen lt sgt st".split())
_CJK_NAME_STOPWORDS = frozenset({
    "老师", "先生", "女士", "小姐", "太太", "夫人", "医生", "教授", "孩子",
    "老人", "女人", "男人", "朋友", "大家", "众人", "他们", "她们", "我们",
    "你们", "有人", "那人", "这人", "什么", "怎么", "这里", "那里", "时候",
    "于是", "因此", "所以", "但是", "可是", "如果", "虽然", "已经", "正在",
    "可以", "应该", "没有", "不是", "一个", "这个", "那个", "自己", "别人",
    "母亲", "父亲", "哥哥", "姐姐", "弟弟", "妹妹", "儿子", "女儿", "妻子",
    "丈夫", "学生", "同学", "主人", "客人", "人们", "夫子", "君子", "小人",
})
_CJK_SPEAKER_RE = re.compile(r"[曰云謂谓言問问對对答說说道]")
#: Function words and common verbs that do not belong inside a transliterated
#: personal name.  Keeping them out of candidate spans prevents a target
#: sentence fragment around the name from being clustered as a variant.
_NAME_FORM_STOP_CHARS = frozenset(
    "的了是在和与也就都很他她它我你们说道这那有不没个上下中来去着过把被给让对向从到"
    "而但却又再还只才吗呢吧啊呀哦笑走开起始结束问看听吃喝拿放关站坐躺睡醒想要能可会"
    "作做为成变使令叫请求回进出起落生死活老少大小多少高低长短新旧好坏真假对错前后左右"
    "内外间时刻天日月年人离留等停转提推")
_CYRILLIC_STOPWORDS = frozenset({
    "он", "она", "они", "оно", "это", "этот", "эта", "эти", "тот", "та", "те",
    "но", "когда", "потом", "однако", "да", "нет", "так", "как", "что", "где",
    "почему", "тогда", "теперь", "здесь", "там", "все", "всё", "я", "ты", "мы",
    "вы", "его", "её", "их", "мой", "твой", "наш", "ваш", "свой", "был", "была",
    "было", "были", "есть", "будет", "можно", "нужно", "надо", "очень", "уже",
    "ещё", "еще", "только", "даже", "вдруг", "снова", "опять", "перед", "после",
    "через", "между", "около", "вокруг", "среди", "возле", "против", "ради",
    "благодаря", "погода", "утро", "вечер", "день", "ночь", "весна", "лето",
    "осень", "зима", "господин", "госпожа",
})
_EXTRA_NAME_STOPWORDS = frozenset("""
however nevertheless therefore meanwhile suddenly finally indeed perhaps maybe
yes no well now then once along away back down here there today yesterday
tomorrow tonight always never often sometimes again already still just only
even also too very quite rather almost enough nothing something anything
everything everyone someone anyone nobody everybody god lord christ jesus
monday tuesday wednesday thursday friday saturday sunday january february
march april may june july august september october november december
english french german russian chinese japanese spanish italian latin greek
british american european chapter part book volume section figure table page
pages appendix note notes press edition university
""".split())


@lru_cache(maxsize=1)
def _english_common_words():
    path = Path(__file__).resolve().parent / "resources" / "en_common.txt"
    try:
        return frozenset(
            line.strip().casefold() for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip())
    except OSError:
        return frozenset()


@lru_cache(maxsize=1)
def _name_stopwords():
    from . import batch_alignment

    return (frozenset(terminology._PROPER_STOPWORDS)
            | _EXTRA_NAME_STOPWORDS
            | frozenset(batch_alignment._ANCHOR_STOPWORDS))


def _name_identity_key(surface):
    """Case/declension-insensitive key for a single name or full name."""
    text = str(surface or "").strip().strip(" ,;:，；：")
    text = terminology._without_possessive(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    if " " in text:
        return " ".join(filter(None, (_name_identity_key(part) for part in text.split())))
    key = text.casefold()
    if _CYRILLIC_TOKEN_RE.match(text):
        for suffix in _CYRILLIC_ENDINGS:
            if key.endswith(suffix) and len(key) - len(suffix) >= 3:
                key = key[:-len(suffix)]
                break
    return key


def _name_surfaces(source):
    """Capitalised name runs in *source*, with titles/determiners stripped."""
    tokens = list(_NAME_TOKEN_RE.finditer(str(source or "")))
    result = []
    index = 0
    while index < len(tokens):
        raw = tokens[index].group(0)
        token = terminology._without_possessive(raw)
        if not token or not token[0].isupper():
            index += 1
            continue
        parts = [(token, tokens[index].start())]
        cursor = index + 1
        while cursor < len(tokens):
            gap = source[tokens[cursor - 1].end():tokens[cursor].start()]
            nxt_raw = tokens[cursor].group(0)
            nxt = terminology._without_possessive(nxt_raw)
            if (re.fullmatch(r"[ \t]+", gap) and nxt and nxt[0].isupper()
                    and nxt.casefold() not in _name_stopwords()):
                parts.append((nxt, tokens[cursor].start()))
                cursor += 1
            else:
                break
        while parts and parts[0][0].casefold().strip(".") in _NAME_LEADER_WORDS:
            parts.pop(0)
        if parts:
            result.append((" ".join(part for part, _pos in parts), parts[0][1],
                           len(parts) > 1, [part for part, _pos in parts]))
        index = cursor
    return result


def _display_surface(record):
    surfaces = record["surfaces"]
    first = record["first_index"]
    return min(surfaces, key=lambda form: (-surfaces[form], first, len(form), form))


def _source_name_candidates(pairs, state):
    """Names repeated in the source, grouped across possessive/declined forms."""
    groups = {}
    token_in_full = defaultdict(set)
    standalone = set()
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping) or pair.get("excluded"):
            continue
        source = str(pair.get("source") or "")
        if not source:
            continue
        for surface, position, multiword, parts in _name_surfaces(source):
            key = _name_identity_key(surface)
            if not key:
                continue
            record = groups.get(key)
            if record is None:
                record = groups[key] = {
                    "key": key, "surfaces": Counter(),
                    "occurrences": defaultdict(list), "non_initial": False,
                    "first_index": index,
                }
            record["surfaces"][surface] += 1
            record["occurrences"][index].append(surface)
            if not terminology._is_sentence_start(source, position):
                record["non_initial"] = True
            if multiword:
                for part in parts:
                    part_key = _name_identity_key(part)
                    if part_key:
                        token_in_full[part_key].add(key)
            else:
                standalone.add(key)
        if _HAN_RUN_RE.search(source):
            for match in _CJK_SPEAKER_RE.finditer(source):
                start = match.start()
                while start > 0 and _HAN_RUN_RE.fullmatch(source[start - 1]):
                    start -= 1
                run = source[start:match.start()]
                if len(run) < 2:
                    continue
                for size in (2, 3):
                    if len(run) < size:
                        continue
                    surface = run[-size:]
                    if surface in _CJK_NAME_STOPWORDS:
                        continue
                    key = _name_identity_key(surface)
                    record = groups.get(key)
                    if record is None:
                        record = groups[key] = {
                            "key": key, "surfaces": Counter(),
                            "occurrences": defaultdict(list), "non_initial": True,
                            "first_index": index,
                        }
                    record["surfaces"][surface] += 1
                    record["occurrences"][index].append(surface)
    # A shared surname belongs to different people; merge a single-token name
    # only when exactly one full name owns it, otherwise drop the bare token.
    for key in sorted(standalone):
        owners = token_in_full.get(key)
        if not owners:
            continue
        standalone_record = groups.get(key)
        if standalone_record is None:
            continue
        if len(owners) == 1:
            owner_key = next(iter(owners))
            owner = groups.get(owner_key)
            if owner is not None and owner_key != key:
                for idx, surfaces in standalone_record["occurrences"].items():
                    owner["occurrences"][idx].extend(surfaces)
                owner["surfaces"].update(standalone_record["surfaces"])
                owner["non_initial"] = owner["non_initial"] or standalone_record["non_initial"]
                del groups[key]
        else:
            del groups[key]

    glossary_keys = set()
    for entry in (state or {}).get("glossary") or []:
        if not isinstance(entry, Mapping) or entry.get("status") == "rejected":
            continue
        for form in [entry.get("source"), *(entry.get("source_aliases") or [])]:
            form_text = spelling(form)
            if form_text:
                glossary_keys.add(_name_identity_key(form_text))
                glossary_keys.add(form_text.casefold())

    registry_by_key = {}
    for record in (state or {}).get("entity_registry") or []:
        if not isinstance(record, Mapping) or record.get("status") == "rejected":
            continue
        for form in [record.get("source_form"), *(record.get("aliases") or [])]:
            form_text = spelling(form)
            if not form_text:
                continue
            for key in (_name_identity_key(form_text), form_text.casefold()):
                registry_by_key.setdefault(key, []).append(record)

    stopwords = _name_stopwords()
    common = _english_common_words()
    candidates = []
    for key, record in groups.items():
        surface = _display_surface(record)
        tokens = surface.split()
        if key in glossary_keys or surface.casefold() in glossary_keys:
            continue
        if len(surface) < 2 or surface.isupper():
            continue
        if len(record["occurrences"]) < 2:
            continue
        if len(tokens) == 1:
            lowered = surface.casefold()
            if lowered in stopwords or lowered in common or lowered in _CYRILLIC_STOPWORDS:
                continue
            if surface in _CJK_NAME_STOPWORDS:
                continue
        else:
            if all(part.casefold() in stopwords or part.casefold() in common
                   for part in tokens):
                continue
        known_records = registry_by_key.get(key, []) or registry_by_key.get(
            surface.casefold(), [])
        known_forms = []
        for rec in known_records:
            values = [rec.get("preferred_target"), rec.get("observed_target")]
            values.extend(
                item.get("target") for item in rec.get("observations") or []
                if isinstance(item, Mapping))
            for value in values:
                text = spelling(value)
                if text and text not in known_forms:
                    known_forms.append(text)
        candidates.append({
            "key": key,
            "source": surface,
            "aliases": sorted({
                form for form in record["surfaces"] if form.casefold() != surface.casefold()}),
            "occurrences": dict(record["occurrences"]),
            "known_forms": known_forms,
        })
    candidates.sort(key=lambda item: (item["key"], item["source"]))
    return candidates


def _han_form_dice(left, right):
    if not left or not right:
        return 0.0
    counts_a = Counter(left)
    counts_b = Counter(right)
    shared = sum(min(counts_a[ch], counts_b.get(ch, 0)) for ch in counts_a)
    return 2.0 * shared / (len(left) + len(right))


def _is_subsequence(short, long):
    cursor = iter(long)
    return all(char in cursor for char in short)


def _component_root(parent, item):
    while parent[item] != item:
        parent[item] = parent[parent[item]]
        item = parent[item]
    return item


def _plausible_han_form(form):
    if len(form) < 2:
        return False
    if any(char in _NAME_FORM_STOP_CHARS for char in form):
        return False
    if form[-1] == form[-2]:
        return False
    return len(set(form)) > 1


def _han_candidates(text, low, high):
    result = set()
    scrubbed = _TARGET_TITLE_RE.sub(" ", str(text or ""))
    for run in _HAN_RUN_RE.findall(scrubbed):
        for length in range(low, high + 1):
            if length > len(run):
                continue
            for start in range(0, len(run) - length + 1):
                form = run[start:start + length]
                if _plausible_han_form(form):
                    result.add(form)
    return result


def _expected_han_lengths(source):
    han = "".join(_HAN_RUN_RE.findall(source))
    if han:
        estimate = max(2, len(han))
    else:
        letters = sum(1 for char in source if char.isalpha())
        estimate = max(2, min(6, round(letters * 0.5)))
    return max(2, estimate - 1), min(8, estimate + 1)


def _fuzzy_han_renderings(source, occurrences, known_forms=()):
    """Extract likely target renderings of *source* from CJK target segments."""
    known_hits = {}
    missing = []
    for idx, target in occurrences:
        hit = ""
        for form in known_forms:
            if form and form.casefold() in target.casefold():
                hit = form
                break
        if hit:
            known_hits[idx] = hit
        else:
            missing.append((idx, target))
    if not missing:
        return known_hits
    normalized = {idx: re.sub(r"\d+", "", " ".join(str(target).split()))
                  for idx, target in missing}
    if not known_hits and len(set(normalized.values())) == 1:
        # Every source occurrence has the same target text (up to digits), so
        # there is no target-name variation to extract.
        return known_hits
    low, high = _expected_han_lengths(source)
    sample = []
    seen_targets = set()
    for idx, target in missing:
        signature = normalized[idx]
        if signature in seen_targets:
            continue
        seen_targets.add(signature)
        sample.append((idx, target))
        if len(sample) >= 8:
            break
    candidates = {idx: _han_candidates(target, low, high)
                  for idx, target in sample}
    best = None
    for length in range(high, low - 1, -1):
        forms = sorted({
            form for forms in candidates.values() for form in forms
            if len(form) == length})
        if not forms:
            continue
        parent = {form: form for form in forms}

        for pos, left in enumerate(forms):
            for right in forms[pos + 1:]:
                if left[0] != right[0] or _han_form_dice(left, right) < 0.49:
                    continue
                root_a = _component_root(parent, left)
                root_b = _component_root(parent, right)
                if root_a != root_b:
                    parent[root_b] = root_a
        components = defaultdict(set)
        for form in forms:
            components[_component_root(parent, form)].add(form)
        for component in components.values():
            chosen = {}
            for idx, _target in sample:
                hits = sorted(component & candidates[idx])
                if hits:
                    chosen[idx] = hits[0]
            distinct = set(chosen.values())
            if len(distinct) < 2:
                continue
            similarities = [
                _han_form_dice(chosen[a], chosen[b])
                for a in sorted(chosen) for b in sorted(chosen) if a < b]
            average = sum(similarities) / len(similarities) if similarities else 0.0
            score = (len(chosen), length, average)
            if best is None or score > best[0]:
                best = (score, set(distinct))
    if best is None:
        if not known_forms:
            return known_hits
        selected_forms = set(known_forms)
    else:
        selected_forms = best[1]
    renderings = dict(known_hits)
    all_forms = set(selected_forms) | set(known_forms)
    for idx, target in missing:
        candidates_all = _han_candidates(target, low, high)
        exact = sorted(candidates_all & all_forms, key=len, reverse=True)
        if exact:
            renderings[idx] = exact[0]
            continue
        best_form, best_score = "", 0.0
        for candidate in sorted(candidates_all):
            for form in all_forms:
                if not form or candidate[0] != form[0]:
                    continue
                score = _han_form_dice(candidate, form)
                if len(candidate) < len(form) and _is_subsequence(candidate, form):
                    score -= 0.35
                if score > best_score:
                    best_form, best_score = candidate, score
        if best_form and best_score >= 0.49:
            renderings[idx] = best_form
    return renderings


def _matching_known_target(target, forms):
    for form in sorted(forms, key=len, reverse=True):
        if form and form.casefold() in target.casefold():
            return form
    return ""


def _latin_form_key(form):
    text = terminology._without_possessive(str(form or "").strip())
    return re.sub(r"[^0-9a-zà-öø-ÿа-яё]+", "", text.casefold())


def _latin_bigram_dice(left, right):
    if len(left) < 2 or len(right) < 2:
        return 0.0
    grams_a = Counter(left[pos:pos + 2] for pos in range(len(left) - 1))
    grams_b = Counter(right[pos:pos + 2] for pos in range(len(right) - 1))
    shared = sum(min(grams_a[gram], grams_b.get(gram, 0)) for gram in grams_a)
    return 2.0 * shared / ((len(left) - 1) + (len(right) - 1))


def _latin_candidates(text):
    """Capitalised word spans in a spaced target, keyed without spacings."""
    tokens = list(_NAME_TOKEN_RE.finditer(str(text or "")))
    stop = _name_stopwords()
    candidates = {}
    index = 0
    while index < len(tokens):
        token = terminology._without_possessive(tokens[index].group(0))
        if not token or not token[0].isupper() or token.casefold() in stop:
            index += 1
            continue
        run = [token]
        cursor = index + 1
        while cursor < len(tokens):
            gap = text[tokens[cursor - 1].end():tokens[cursor].start()]
            nxt = terminology._without_possessive(tokens[cursor].group(0))
            if (re.fullmatch(r"[ \t]+", gap) and nxt and nxt[0].isupper()
                    and nxt.casefold() not in stop):
                run.append(nxt)
                cursor += 1
            else:
                break
        for start in range(len(run)):
            for end in range(start + 1, min(len(run), start + 3) + 1):
                parts = run[start:end]
                if any(part.casefold() in stop or part.casefold() in _name_stopwords()
                       for part in parts):
                    continue
                display = " ".join(parts)
                key = _latin_form_key(display)
                if len(key) < 3:
                    continue
                variants = candidates.setdefault(key, set())
                variants.add(display)
        index = cursor
    return candidates


def _fuzzy_latin_renderings(source, occurrences, known_forms=()):
    known_hits = {}
    missing = []
    for idx, target in occurrences:
        hit = _matching_known_target(target, known_forms)
        if hit:
            known_hits[idx] = hit
        else:
            missing.append((idx, target))
    if not missing:
        return known_hits
    normalized = {idx: re.sub(r"\d+", "", " ".join(str(target).split()))
                  for idx, target in missing}
    if not known_hits and len(set(normalized.values())) == 1:
        return known_hits
    candidates = {idx: _latin_candidates(target) for idx, target in missing}
    sample = sorted(candidates)
    keys = sorted({key for found in candidates.values() for key in found})
    parent = {key: key for key in keys}

    for pos, left in enumerate(keys):
        for right in keys[pos + 1:]:
            if abs(len(left) - len(right)) > 2:
                continue
            if _latin_bigram_dice(left, right) >= 0.65:
                root_a = _component_root(parent, left)
                root_b = _component_root(parent, right)
                if root_a != root_b:
                    parent[root_b] = root_a
    components = defaultdict(set)
    for key in keys:
        components[_component_root(parent, key)].add(key)
    best = None
    for component in components.values():
        per_target = {}
        for idx in sample:
            hits = sorted(component & set(candidates[idx]), key=lambda k: (-len(k), k))
            if hits:
                per_target[idx] = hits[0]
        if len(set(per_target.values())) < 2:
            continue
        score = (len(per_target), max(len(key) for key in per_target.values()))
        if best is None or score > best[0]:
            best = (score, component)
    if best is None:
        if not known_forms:
            return known_hits
        selected = {_latin_form_key(form) for form in known_forms if _latin_form_key(form)}
    else:
        selected = set(best[1])
    renderings = dict(known_hits)
    for idx, _target in missing:
        found = candidates[idx]
        exact = sorted(selected & set(found), key=lambda k: (-len(k), k))
        if exact:
            key = exact[0]
            renderings[idx] = max(found[key], key=lambda form: (len(form), form))
            continue
        best_key, best_display, best_score = "", "", 0.0
        for key, displays in found.items():
            for selected_key in selected:
                if abs(len(key) - len(selected_key)) > 2:
                    continue
                score = _latin_bigram_dice(key, selected_key)
                if score > best_score:
                    best_key, best_display, best_score = (
                        key, max(displays, key=lambda form: (len(form), form)), score)
        if best_key and best_score >= 0.65:
            renderings[idx] = best_display
    return renderings


def _name_renderings(candidate, pairs):
    occurrences = []
    for idx in sorted(candidate["occurrences"]):
        if not (0 <= idx < len(pairs)):
            continue
        pair = pairs[idx]
        if not isinstance(pair, Mapping) or pair.get("excluded"):
            continue
        target = str(pair.get("target") or "").strip()
        if not target:
            continue
        occurrences.append((idx, target))
    if len({idx for idx, _target in occurrences}) < 2:
        return [], {}
    known_forms = list(candidate.get("known_forms") or [])
    source_forms = [candidate["source"], *candidate["aliases"]]
    known_forms.extend(form for form in source_forms if form not in known_forms)
    renderings = {}
    if all(_HAN_RUN_RE.search(target) for _idx, target in occurrences):
        renderings = _fuzzy_han_renderings(
            candidate["source"], occurrences, known_forms)
    elif all(not _HAN_RUN_RE.search(target) for _idx, target in occurrences):
        renderings = _fuzzy_latin_renderings(
            candidate["source"], occurrences, known_forms)
    else:
        for idx, target in occurrences:
            hit = _matching_known_target(target, known_forms)
            if hit:
                renderings[idx] = hit
    rows = []
    for idx, target in occurrences:
        form = renderings.get(idx, "")
        rows.append({
            "index": idx,
            "source": str(pairs[idx].get("source") or ""),
            "target": target,
            "variants": [form] if form else [],
            "readonly": bool(pairs[idx].get("readonly")),
        })
    return rows, renderings


#: Characters that transliterated foreign names are written with.  Two renderings of
#: one name differ in these; ordinary words next to a name differ in others.
_TRANSLITERATION_CHARS = frozenset(
    "阿埃艾爱安昂奥澳巴芭白百柏班邦包鲍保贝倍本比彼毕宾滨波伯博布达大戴丹当道德登邓迪蒂狄丁"
    "杜都顿多朵厄恩尔耳法范凡方菲斐费芬丰冯夫弗福佛富盖甘冈高戈哥格葛根贡古瓜圭郭哈海汉翰豪赫"
    "黑亨洪侯胡华怀惠霍基吉季加贾嘉简姜杰金津京久喀卡凯坎康考柯科可克肯孔库夸奎昆拉腊莱赖兰朗"
    "劳勒雷蕾黎李里理丽莉利立连廉良列烈林琳灵留隆龙卢鲁露伦罗洛吕马玛迈麦曼芒毛梅美门蒙孟弥米"
    "密蜜敏明摩莫默姆穆拿娜纳乃南瑙内嫩尼妮涅宁纽农努诺女欧帕派潘庞佩彭皮匹平珀普漆齐奇契恰钱"
    "乔切钦琴青丘琼让热仁日荣茹儒瑞若萨塞赛森沙莎珊山尚香绍舍申圣胜施什石史士舒朔丝斯思松苏"
    "素索塔泰坦汤唐陶特藤提田铁汀廷通图托陀瓦万旺威韦维魏温文翁沃乌武伍西希锡席夏显肖谢辛欣兴"
    "休修许雪逊雅亚延扬杨耶叶伊依易因英尤于约月泽扎詹珍芝治朱茱卓兹子宗祖佐措")


def _same_transliteration(left, right):
    """Whether two Chinese renderings read as spellings of one foreign name.

    Precision first: a wrong pair would offer to replace ordinary words.
    """
    if len(left) != len(right) or len(left) < 3:
        return False
    different = [(a, b) for a, b in zip(left, right) if a != b]
    shared = len(left) - len(different)
    if not different:
        return False
    if shared >= 2 and len(different) * 5 <= len(left) * 2:
        return all(a in _TRANSLITERATION_CHARS and b in _TRANSLITERATION_CHARS
                   for a, b in different)
    if left[0] != right[0] or any(
            char not in _TRANSLITERATION_CHARS and char != "·" for char in left + right):
        return False
    common = SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks()
    return sum(block.size for block in common) * 2 >= len(left)


def _same_name_rendering(left, right, source_forms):
    """Whether two renderings are close enough to be one name written two ways."""
    if not (_HAN_RUN_RE.search(left) or _HAN_RUN_RE.search(right)):
        return True         # spaced scripts were already clustered by spelling
    if _same_transliteration(left, right):
        return True
    # A classical name kept as it is beside its honorific form (孔子 / 孔夫子).
    for name, other in ((left, right), (right, left)):
        if (name in source_forms and _HAN_RUN_RE.fullmatch(name)
                and len(other) == len(name) + 1
                and other[0] == name[0] and other.endswith("夫子")):
            return True
    return False


def unregistered_name_conflicts(state):
    """Repeated unregistered names whose target rendering varies in one book.

    Read-only: returns candidate records for the existing consistency report
    and repair preview.  Nothing is written to the task state here.
    """
    state = state if isinstance(state, Mapping) else {}
    pairs = state.get("pairs") or []
    if not pairs:
        return []
    conflicts = []
    for candidate in _source_name_candidates(pairs, state):
        rows, renderings = _name_renderings(candidate, pairs)
        if not rows or not renderings:
            continue
        normalized = {}
        for idx, form in renderings.items():
            key = spelling(form).casefold().rstrip("的")
            if key:
                normalized[idx] = key
        counts = Counter(normalized.values())
        first_seen = {}
        for row in rows:
            key = normalized.get(row["index"])
            if key and key not in first_seen:
                first_seen[key] = row["index"]
        source_forms = {candidate["source"], *candidate["aliases"]}
        mates = {
            key: {other for other in counts
                  if other != key and _same_name_rendering(key, other, source_forms)}
            for key in counts}
        linked = [key for key in counts if mates[key]]
        if not linked:
            continue
        preferred_key = min(
            linked, key=lambda key: (-counts[key], first_seen.get(key, 0), key))
        kept = {preferred_key, *mates[preferred_key]}
        # Anything else found near the name is not a rendering of it: never offer to change it.
        renderings = {idx: form for idx, form in renderings.items()
                      if normalized.get(idx) in kept}
        rows = [row if row["index"] in renderings else {**row, "variants": []} for row in rows]
        preferred = next(renderings[idx] for idx in sorted(renderings)
                         if normalized[idx] == preferred_key)
        observed = sorted(
            {form for idx, form in renderings.items() if normalized[idx] != preferred_key},
            key=lambda value: (value.casefold(), value))
        segments = [row["index"] for row in rows]
        conflicts.append({
            "id": "unregistered-" + re.sub(r"[\W_]+", "-", candidate["key"]).strip("-"),
            "key": candidate["key"],
            "source_form": candidate["source"],
            "aliases": candidate["aliases"],
            "preferred_target": preferred,
            "observed_targets": observed,
            "entity_type": "person",
            "behavior": "translate",
            "status": "observed",
            "provenance": "generated_detection",
            "observations": [
                {"target": renderings[row["index"]], "segment_id": row["index"],
                 "provenance": "generated_detection"}
                for row in rows if row["index"] in renderings],
            "occurrences": segments,
            "rows": rows,
        })
    conflicts.sort(key=lambda item: (item["source_form"].casefold(), item["key"]))
    return conflicts
