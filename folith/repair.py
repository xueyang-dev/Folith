"""Formal-target / shadow-target repair lifecycle."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from . import script_leak


def _content_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _input_hash(overlay: Dict[str, Any]) -> str:
    return _content_hash({
        "sources": list(overlay.get("input_sources") or []),
        "formal_targets": list(overlay.get("formal_targets") or []),
        "findings": list(overlay.get("input_findings") or []),
        "finding_segment_ids": list(overlay.get("finding_segment_ids") or []),
    })


#: Quoted / backticked spans that may carry examples, original spellings or
#: metalinguistic citations.  Ordinary dialogue quotes are not protected.
_QUOTE_PATTERNS = (
    re.compile(r"“([^”]+)”"),
    re.compile(r"「([^」]+)」"),
    re.compile(r"『([^』]+)』"),
    re.compile(r'"([^"\n]+)"'),
    re.compile(r"‘([^’]+)’"),
    re.compile(r"`([^`\n]+)`"),
)
_INLINE_PLACEHOLDER_RE = re.compile(r"⟦/?\d+⟧")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_CN_NUMERAL_RE = re.compile(r"[〇零一二两三四五六七八九十百千万亿]+")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_HASHTAG_RE = re.compile(r"#[A-Za-z0-9_]+")
# Preserved identifiers stop at whitespace, non-ASCII text (CJK, Kana,
# Hangul, ...), fullwidth punctuation, quotes and brackets.  A bare ``\S+``
# swallowed adjacent Chinese prose/numbers (e.g. ``…/1234，共3页``), which
# then let the guard drop real content.  The tail excludes sentence
# punctuation so prose commas/periods stay outside the identifier.
_URL_TOKEN_CHARS = r"A-Za-z0-9._~:/?#@!$&*+=%\-"
_URL_TOKEN_BODY = rf"[{_URL_TOKEN_CHARS}]"
_URL_TOKEN_TAIL = r"[A-Za-z0-9_~/?#@!$&*+=%\-]"
_PRESERVED_ID_RE = re.compile(
    rf"https?://{_URL_TOKEN_BODY}*{_URL_TOKEN_TAIL}"
    rf"|www\.{_URL_TOKEN_BODY}*{_URL_TOKEN_TAIL}"
    rf"|10\.\d{{4,9}}/{_URL_TOKEN_BODY}*{_URL_TOKEN_TAIL}"
    r"|[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
    re.IGNORECASE)
_URL_TOKEN_INVALID_RE = re.compile(
    rf"[^{_URL_TOKEN_CHARS}]")


def _without_preserved_ids(text: str) -> str:
    """Remove URLs/e-mails/DOIs before numeric comparison.

    Numbers inside preserved identifiers are checked by the identifier rule
    (a URL may be corrected to another valid URL by #860), not as standalone
    numbers that a repair silently dropped.
    """
    return _PRESERVED_ID_RE.sub(" ", str(text or ""))


def _is_valid_url(token: str) -> bool:
    token = str(token or "")
    if not token or token != token.strip():
        return False
    if _URL_TOKEN_INVALID_RE.search(token):
        return False
    if token[-1] in ".,;:!?":
        return False
    if not re.match(r"https?://", token, re.IGNORECASE):
        return False
    try:
        parsed = urlsplit(token)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = parsed.hostname or ""
    if host.endswith("."):
        host = host[:-1]
    if not host or host.startswith("."):
        return False
    labels = host.split(".")
    return all(label for label in labels)


def _is_valid_url_replacement(formal_ids: Counter, candidate_ids: Counter,
                              missing_ids: Counter) -> bool:
    """Allow only replacing removed URL(s) with another valid URL.

    Plain link deletion, e-mail/DOI changes and mixed removals still fail the
    preserved-token check.
    """
    if not missing_ids or not all(_is_valid_url(token) for token in missing_ids):
        return False
    formal_urls = sum(1 for token in formal_ids.elements() if _is_valid_url(token))
    candidate_urls = sum(1 for token in candidate_ids.elements() if _is_valid_url(token))
    return candidate_urls >= formal_urls

_EXAMPLE_CONTEXT = (
    "word", "term", "spell", "case", "example", "sentence", "phrase",
    "means", "called", "writing", "reads", "pronounced", "word",
    "hashtag", "tag", "title", "name", "poem", "verse", "original",
    "retain", "article", "letter", "phrase",
    "词", "单词", "拼写", "大小写", "例", "例句", "术语", "写作", "叫做",
    "意思是", "短语", "句子", "引号", "读音", "发音", "标签", "话题",
    "作品", "书名", "人名", "地名", "标题", "诗", "原文", "原样", "保留",
    "写法", "表示", "冠词", "字母", "单数", "复数", "用法", "里的", "中的",)
_CN_DIGITS = {"〇": 0, "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_BIG_UNITS = {"万": 10000, "亿": 100000000}


def _normalised(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _quote_key(text: Any) -> str:
    """Whitespace-normalised but case-preserving: case distinctions matter."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _quoted_blocks(text: str) -> List[Tuple[str, str, str, bool]]:
    found: List[Tuple[str, str, str, bool]] = []
    for pattern in _QUOTE_PATTERNS:
        for match in pattern.finditer(text or ""):
            block = next((group for group in match.groups() if group), "")
            if not block.strip():
                continue
            before = text[max(0, match.start() - 24):match.start()]
            after = text[match.end():match.end() + 24]
            found.append((block, before, after, match.group(0).startswith("`")))
    return found


def _primary_script(text: str) -> Optional[str]:
    counts = script_leak.script_counts(text or "")
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def _protected_quotes(text: str, target_lang: Any) -> List[str]:
    """Only examples/metalinguistic quotations are protected, not dialogue."""
    blocks = _quoted_blocks(text)
    if not blocks:
        return []
    allowed = script_leak.allowed_scripts(str(target_lang or ""))         if target_lang else None
    preferred = (allowed - {"latin"}) if allowed else set()
    protected: List[str] = []
    # Case-distinction pairs (Москва / москва) are one metalinguistic example.
    by_fold: Dict[str, List[str]] = {}
    for block, _before, _after, _backtick in blocks:
        by_fold.setdefault(block.casefold(), []).append(block)
    for variants in by_fold.values():
        if len({_quote_key(value) for value in variants}) > 1:
            protected.extend(variants)
    for block, before, after, backtick in blocks:
        if backtick:
            protected.append(block)
            continue
        context = f"{before} {after}".casefold()
        if any(marker in context for marker in _EXAMPLE_CONTEXT):
            protected.append(block)
            continue
        block_script = _primary_script(block)
        if preferred and block_script and block_script not in preferred:
            # A Latin/Cyrillic quote inside a Chinese/Arabic target is an
            # example or a preserved original, not ordinary dialogue.
            protected.append(block)
    # Stable order, de-duplicated.
    return list(dict.fromkeys(protected))


def _visible(text: str) -> str:
    return _INLINE_PLACEHOLDER_RE.sub(" ", text)


def _parse_cn_number(text: str) -> Optional[int]:
    total = 0
    section = 0
    number = 0
    saw = False
    for char in text:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
            saw = True
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
            saw = True
        elif char in _CN_BIG_UNITS:
            section += number
            total += (section or 1) * _CN_BIG_UNITS[char]
            section = 0
            number = 0
            saw = True
        else:
            return None
    return total + section + number if saw else None


def _is_cjk_letter(char: str) -> bool:
    return bool(char) and char.isalpha() and (
        "\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff")


def _foreign_tokens_are_examples(formal: str, missing: Counter) -> bool:
    """True when a removed Latin token is an example/proper original."""
    folded = str(formal or "").casefold()
    for token in missing:
        raw_token = str(token)
        # A capitalised token in an already-translated target is a proper
        # name/title/poem word: translating or replacing it needs review.
        if raw_token[:1].isupper():
            return True
        for match in re.finditer(re.escape(raw_token.casefold()), folded):
            window = folded[max(0, match.start() - 24):match.end() + 24]
            if any(marker in window for marker in _EXAMPLE_CONTEXT):
                return True
    return False


def _only_deleted_tokens(formal: str, candidate: str,
                         missing: Counter) -> bool:
    """True when candidate differs from formal only by deleting tokens."""
    def strip_tokens(text: str) -> str:
        visible = _visible(text)
        for token in missing:
            visible = re.sub(
                r"(?<![A-Za-z])" + re.escape(str(token)) + r"(?![A-Za-z])",
                " ", visible)
        return re.sub(r"[\s，。！？、；：,.!?;:]+", "", visible)
    return strip_tokens(formal) == strip_tokens(candidate)


def _number_values(text: str) -> Counter:
    values: Counter = Counter()
    text = text or ""
    for match in _NUMBER_RE.finditer(text):
        raw = match.group(0).replace(",", "").replace("，", "")
        try:
            number = float(raw)
        except ValueError:
            continue
        values[format(number, ".10g")] += 1
    for match in _CN_NUMERAL_RE.finditer(text):
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        # ``第一`` / ``三只`` are words, not a numeric quantity; only a
        # standalone numeral participates in the value comparison.
        if _is_cjk_letter(before) or _is_cjk_letter(after):
            continue
        parsed = _parse_cn_number(match.group(0))
        if parsed is not None:
            values[str(parsed)] += 1
    return values


def _cn_number(value: int) -> str:
    """Small integer to a common Chinese numeral string (0..9999)."""
    digits = "零一二三四五六七八九"
    if value < 10:
        return digits[value]
    if value < 20:
        return "十" + (digits[value % 10] if value % 10 else "")
    if value < 100:
        return digits[value // 10] + "十" + (
            digits[value % 10] if value % 10 else "")
    if value < 1000:
        rest = value % 100
        head = digits[value // 100] + "百"
        if not rest:
            return head
        if rest < 10:
            return head + "零" + digits[rest]
        return head + _cn_number(rest)
    if value < 10000:
        rest = value % 1000
        head = digits[value // 1000] + "千"
        if not rest:
            return head
        if rest < 100:
            return head + "零" + _cn_number(rest)
        return head + _cn_number(rest)
    return str(value)


def _guard_result(accepted: bool, status: str, reason: str,
                  signals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"accepted": bool(accepted), "status": status,
            "reason": reason, "signals": dict(signals or {})}


def repair_candidate_guard(
    source: Any,
    formal_target: Any,
    candidate_target: Any,
    *,
    finding: Optional[Mapping[str, Any]] = None,
    is_incomplete: Optional[Any] = None,
    target_lang: Any = None,
) -> Dict[str, Any]:
    """Decide whether a repair candidate may replace one formal target.

    Content preservation is checked by entity/example, not by a raw length
    ratio: normal compression is allowed.  Numbers compare by value (``3`` ==
    ``三`` == ``3.0``).  Quotes are protected only when they are examples or
    metalinguistic citations.  Target-script checks use the target language's
    writing system, so Latin targets accept normal edits while non-Latin targets
    cannot be silently replaced with a different script.
    """
    formal = str(formal_target or "")
    candidate = str(candidate_target or "").strip()
    if not candidate:
        return _guard_result(False, "rejected", "empty_candidate")

    if is_incomplete is not None:
        try:
            candidate_incomplete = bool(is_incomplete(source, candidate))
            formal_incomplete = bool(is_incomplete(source, formal))
        except Exception:
            candidate_incomplete = formal_incomplete = False
        if candidate_incomplete and not formal_incomplete:
            return _guard_result(False, "rejected", "incomplete_translation")

    protected_quotes = _protected_quotes(formal, target_lang)
    candidate_key = _quote_key(candidate)
    missing_quotes = [block for block in protected_quotes
                      if _quote_key(block) not in candidate_key]
    if missing_quotes:
        return _guard_result(
            False, "rejected", "quoted_span_removed",
            {"missing_quoted": missing_quotes[:5]})

    formal_placeholders = Counter(_INLINE_PLACEHOLDER_RE.findall(formal))
    candidate_placeholders = Counter(_INLINE_PLACEHOLDER_RE.findall(candidate))
    if formal_placeholders - candidate_placeholders:
        return _guard_result(
            False, "rejected", "inline_placeholder_removed",
            {"missing_placeholders": sorted(formal_placeholders - candidate_placeholders)})

    formal_numbers = _number_values(_without_preserved_ids(formal))
    candidate_numbers = _number_values(_without_preserved_ids(candidate))
    missing_numbers = formal_numbers - candidate_numbers
    if missing_numbers:
        # Localisation may write an Arabic digit as a Chinese numeral.
        still_missing = []
        for value, count in missing_numbers.items():
            try:
                chinese = _cn_number(int(float(value)))
            except (TypeError, ValueError):
                chinese = ""
            if not chinese or chinese not in candidate:
                still_missing.append(value)
        if still_missing:
            return _guard_result(
                False, "rejected", "number_removed",
                {"missing_numbers": sorted(still_missing)})

    formal_ids = Counter(_PRESERVED_ID_RE.findall(formal))
    candidate_ids = Counter(_PRESERVED_ID_RE.findall(candidate))
    missing_ids = formal_ids - candidate_ids
    if missing_ids and not _is_valid_url_replacement(
            formal_ids, candidate_ids, missing_ids):
        return _guard_result(
            False, "rejected", "preserved_token_removed",
            {"missing_ids": sorted(missing_ids)})

    allowed = script_leak.allowed_scripts(str(target_lang or ""))         if target_lang else None
    if allowed is not None:
        preferred = allowed - {"latin"}
        if preferred:
            formal_counts = script_leak.script_counts(formal)
            candidate_counts = script_leak.script_counts(candidate)
            formal_target = any(formal_counts.get(script) for script in preferred)
            candidate_target = any(candidate_counts.get(script) for script in preferred)
            if formal_target and not candidate_target:
                return _guard_result(False, "rejected", "target_script_removed")
            if not formal_target and candidate_target:
                return _guard_result(True, "accepted", "")
            if formal_target and candidate_target:
                leaked = script_leak.leaked_scripts(source, candidate, target_lang)
                if leaked:
                    return _guard_result(
                        False, "rejected", "source_script_residue",
                        {"leaked_scripts": dict(leaked)})
                formal_tags = Counter(_HASHTAG_RE.findall(formal))
                candidate_tags = Counter(_HASHTAG_RE.findall(candidate))
                missing_tags = formal_tags - candidate_tags
                if missing_tags:
                    return _guard_result(
                        False, "needs_review", "hashtag_removed",
                        {"missing_hashtags": sorted(missing_tags)[:8]})
                formal_latin = Counter(_LATIN_WORD_RE.findall(_visible(formal)))
                candidate_latin = Counter(_LATIN_WORD_RE.findall(_visible(candidate)))
                missing_latin = formal_latin - candidate_latin
                if missing_latin and _foreign_tokens_are_examples(formal, missing_latin):
                    return _guard_result(
                        False, "needs_review", "foreign_tokens_removed",
                        {"missing_tokens": sorted(missing_latin)[:8],
                         "finding_type": str((finding or {}).get("type") or "")})
                if missing_latin and _only_deleted_tokens(
                        formal, candidate, missing_latin):
                    return _guard_result(
                        False, "needs_review", "source_fragment_deleted_only",
                        {"missing_tokens": sorted(missing_latin)[:8]})
        else:
            # Latin target: allowed is {"latin"}.  A candidate in another
            # writing system is a wrong-language replacement, not an edit.
            # Quotes the guard already classified as examples may legitimately
            # keep their source script; exclude them from this check.
            candidate_script_text = candidate
            for block in _protected_quotes(formal, target_lang):
                candidate_script_text = candidate_script_text.replace(block, " ")
            formal_counts = script_leak.script_counts(formal)
            candidate_counts = script_leak.script_counts(candidate_script_text)
            unexpected = {
                script: count for script, count in candidate_counts.items()
                if script not in allowed
            }
            if unexpected:
                return _guard_result(
                    False, "rejected", "unexpected_target_script",
                    {"unexpected_scripts": dict(unexpected)})
            if formal_counts.get("latin") and not candidate_counts.get("latin"):
                return _guard_result(False, "rejected", "target_script_removed")

    return _guard_result(True, "accepted", "")


def _finding_index(finding: Mapping[str, Any]) -> Optional[int]:
    value = finding.get("segment_index", finding.get("segment_id"))
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def apply_repair_candidates(
    formal_targets: Sequence[str],
    candidates: Sequence[str],
    applied_indexes: Sequence[int],
    pairs: Sequence[Mapping[str, Any]],
    *,
    findings: Sequence[Mapping[str, Any]],
    sources: Sequence[str] = (),
    is_incomplete: Optional[Any] = None,
    clean: Optional[Any] = None,
    normalise: Optional[Any] = None,
    target_lang: Any = None,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Apply only alerted, content-preserving candidates; keep the rest formal.

    The model may return rewrites for every segment in a batch.  This helper
    records a decision for every candidate but only writes ``shadow_targets``
    when the segment actually triggered one of ``findings`` and the candidate
    passes :func:`repair_candidate_guard`.
    """
    shadow = [str(item or "") for item in formal_targets]
    formal_by_index = {index: shadow[index] for index in range(len(shadow))}
    finding_by_index: Dict[int, Mapping[str, Any]] = {}
    for finding in findings:
        if not isinstance(finding, Mapping):
            continue
        index = _finding_index(finding)
        if index is not None and index not in finding_by_index:
            finding_by_index[index] = finding

    decisions: List[Dict[str, Any]] = []
    seen = set()
    for position, index in enumerate(applied_indexes):
        if index in seen or not 0 <= index < len(shadow):
            continue
        seen.add(index)
        decision: Dict[str, Any] = {
            "segment_index": index, "status": "rejected", "reason": "",
        }
        pair = pairs[index] if index < len(pairs) and isinstance(pairs[index], Mapping) else {}
        if pair.get("from_tm"):
            decision["reason"] = "from_tm"
            decisions.append(decision)
            continue
        if index not in finding_by_index:
            decision["reason"] = "not_alerted"
            decisions.append(decision)
            continue
        raw = candidates[position] if position < len(candidates) else ""
        if not str(raw or "").strip():
            decision["reason"] = "empty_candidate"
            decisions.append(decision)
            continue
        source = sources[index] if index < len(sources) else ""
        try:
            if normalise is not None:
                candidate = str(normalise(raw, source)).strip()
            else:
                candidate = str(clean(raw) if clean is not None else raw).strip()
        except Exception:
            decision["reason"] = "candidate_clean_failed"
            decisions.append(decision)
            continue
        formal = formal_by_index[index]
        if candidate == formal:
            decision["status"] = "unchanged"
            decisions.append(decision)
            continue
        result = repair_candidate_guard(
            source, formal, candidate,
            finding=finding_by_index[index], is_incomplete=is_incomplete,
            target_lang=target_lang)
        decision["status"] = str(result["status"])
        decision["reason"] = str(result["reason"])
        if result.get("signals"):
            decision["signals"] = dict(result["signals"])
        if result["accepted"]:
            shadow[index] = candidate
            decision["status"] = "accepted"
        elif decision["status"] == "needs_review":
            decision["candidate"] = candidate
        decisions.append(decision)
    return shadow, decisions


def create_overlay(
    formal_targets: Sequence[str],
    shadow_targets: Sequence[str],
    findings: Sequence[Dict[str, Any]],
    source: str,
    sources: Sequence[str] = (),
    finding_segment_ids: Optional[Sequence[int]] = None,
    repair_decisions: Optional[Sequence[Mapping[str, Any]]] = None,
    target_lang: Any = None,
) -> Dict[str, Any]:
    """Create a pending repair overlay without mutating the formal target."""
    formal = list(formal_targets)
    shadow = list(shadow_targets)
    finding_records = [dict(item) for item in findings or []]
    segment_ids = list(finding_segment_ids) if finding_segment_ids is not None else [
        item.get("segment_id", item.get("segment_index")) for item in finding_records
    ]
    if len(segment_ids) == len(finding_records):
        for item, segment_id in zip(finding_records, segment_ids):
            item["segment_id"] = segment_id
            item.pop("segment_index", None)
    decisions = [dict(item) for item in repair_decisions or ()]
    guard_blocked = False
    if repair_decisions is None and sources \
            and len(sources) == len(formal) == len(shadow):
        for index, (input_source, old, new) in enumerate(
                zip(sources, formal, shadow)):
            result = repair_candidate_guard(
                input_source, old, new, target_lang=target_lang)
            if result["accepted"]:
                continue
            shadow[index] = old
            guard_blocked = True
            decisions.append({
                "segment_index": index, "status": result["status"],
                "reason": result["reason"], **(
                    {"candidate": new} if result["status"] == "needs_review" else {}),
            })
    return {
        "source": source,
        "status": "pending",
        "formal_targets": formal,
        "shadow_targets": shadow,
        "finding_segment_ids": segment_ids,
        "input_sources": list(sources or []),
        "input_findings": finding_records,
        "input_hash": _input_hash({
            "input_sources": list(sources or []),
            "formal_targets": formal,
            "input_findings": finding_records,
            "finding_segment_ids": segment_ids,
        }),
        "candidate_hash": _content_hash(shadow),
        "repair_decisions": decisions,
        "guard_blocked": guard_blocked,
    }


def evaluate_overlay(
    overlay: Dict[str, Any],
    deterministic_findings: Sequence[Dict[str, Any]],
    blind_findings: Sequence[Dict[str, Any]] = (),
    blind_failed: bool = False,
    review_identity: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Promote only a clean overlay; otherwise keep the formal target intact."""
    severe = lambda finding: finding.get("severity") in ("blocking", "actionable")
    candidate_hash = overlay.get("candidate_hash")
    candidate_matches = candidate_hash == _content_hash(overlay.get("shadow_targets") or [])
    input_matches = not {"input_sources", "input_findings"}.issubset(overlay) \
        or overlay.get("input_hash") == _input_hash(overlay)
    identity_matches = review_identity is None or all(
        review_identity.get(key) == overlay.get(key)
        for key in ("input_hash", "candidate_hash")
    )
    if candidate_hash and not candidate_matches:
        overlay["status"] = "rejected"
        overlay["rejection"] = "candidate_hash_mismatch"
    elif not input_matches:
        overlay["status"] = "rejected"
        overlay["rejection"] = "input_hash_mismatch"
    elif not identity_matches:
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review_identity_mismatch"
    elif overlay.get("guard_blocked"):
        overlay["status"] = "rejected"
        overlay["rejection"] = "repair_guard"
    elif any(severe(item) for item in deterministic_findings):
        overlay["status"] = "rejected"
        overlay["rejection"] = "deterministic_qa"
    elif blind_failed:
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review_failed"
    elif any(severe(item) for item in blind_findings):
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review"
    else:
        overlay["status"] = "accepted"
    overlay["deterministic_findings"] = [dict(item) for item in deterministic_findings]
    overlay["blind_findings"] = [dict(item) for item in blind_findings]
    return overlay


def promoted_targets(overlay: Dict[str, Any]) -> List[str]:
    """Return candidate targets only after explicit overlay acceptance."""
    if overlay.get("status") == "accepted":
        return list(overlay.get("shadow_targets") or [])
    return list(overlay.get("formal_targets") or [])
