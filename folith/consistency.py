"""Review current entity spellings and preview narrowly scoped human repairs."""
import re
from collections.abc import Mapping
from functools import lru_cache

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
