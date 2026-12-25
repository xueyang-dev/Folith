"""Deterministic placeholder, variable, and inline tag protection checker (#1098).

Reuses the placeholder conventions from :mod:`folith.translation_planner`
(mustache ``{{...}}``, named braces ``{name}``, and printf ``%s``/``%d``/``%1$s``)
and extends them consistently for tabular/localization formats (CSV/TSV, JSON,
PO, RPY, XLSX, YAML).

Returns only stable ASCII codes, token text, and character offsets—never prose
sentences and never invoking any LLM.
"""
from __future__ import annotations

import collections
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Reuse the base placeholder rules from translation_planner so both modules agree.
from folith.translation_planner import _PLACEHOLDER_RULES as _PLANNER_PLACEHOLDER_RULES

_RENPY_FORMATS = frozenset({"rpy", "renpy"})

_RENPY_PAIRED_TAGS = frozenset({
    "a", "alpha", "alt", "b", "color", "cps", "font", "i", "k", "noalt",
    "outlinecolor", "plain", "rb", "rt", "s", "shader", "size", "u",
})
_RENPY_VOID_TAGS = frozenset({
    "clear", "done", "fast", "image", "nw", "p", "space", "vspace", "w",
})
_HTML_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})
_ICU_TYPES = frozenset({"plural", "select", "selectordinal"})
_ICU_PLURAL_KEYWORDS = frozenset({"zero", "one", "two", "few", "many", "other"})

# Patterns aligned with translation_planner._PLACEHOLDER_RULES
_MUSTACHE_RE = re.compile(r"\{\{\s*[^{}\n]{1,40}?\s*\}\}")
_BRACE_VAR_RE = re.compile(
    r"\{\s*(?:[A-Za-z_][A-Za-z0-9_.\-]*|\d+)(?:![rsa])?(?::[^{}\n]{1,32})?\s*\}"
)
_RENPY_TAG_RE = re.compile(
    r"\{(?P<close>/)?(?P<name>[A-Za-z][A-Za-z0-9_]*)(?:=(?P<arg>[^{}\n]+))?\}"
)
_RENPY_VAR_RE = re.compile(
    r"\[[A-Za-z_][A-Za-z0-9_.\[\]'\"-]*(?:![A-Za-z]+)?(?::[^\]\n]{1,32})?\]"
)
_PRINTF_ESCAPE_RE = re.compile(r"%%")
_PRINTF_NAMED_RE = re.compile(
    r"%\([A-Za-z_][A-Za-z0-9_.\-]*\)[#0\-+]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrsba@]"
)
_PRINTF_INDEXED_RE = re.compile(
    r"%([1-9]\d*)\$[#0\-+]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrsba@]"
)
# No space flag allowed so "100% sure" / "50% discount" never false-positive.
_PRINTF_POS_RE = re.compile(
    r"%(?!\d+\$)[#0\-+]?(?:\d+|\*)?(?:\.(?:\d+|\*))?(?:ll|hh|[hlLzjt])?[diouxXeEfFgGcrsba@]"
)
_DOLLAR_BRACE_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_.\-]*\}")
_DOLLAR_VAR_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
_HTML_CLOSE_TAG_RE = re.compile(r"</(?P<name>[A-Za-z][A-Za-z0-9_:-]*)\s*>")
_HTML_OPEN_TAG_RE = re.compile(
    r"<(?P<name>[A-Za-z][A-Za-z0-9_:-]*)"
    r"(?:"
    r"=[#A-Za-z0-9_.,%+\-]+"
    r"|"
    r"(?:\s+[A-Za-z_:][\w:.-]*\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`/]+))*"
    r")"
    r"\s*(?P<self>/)?>"
)
_ICU_HEAD_RE = re.compile(
    r"\{\s*(?P<var>[A-Za-z_][A-Za-z0-9_]*)\s*,\s*(?P<type>[A-Za-z_][A-Za-z0-9_]*)\s*,",
)
_ICU_BRANCH_KEY_RE = re.compile(r"\s*(=[0-9]+|[A-Za-z_][A-Za-z0-9_-]*)\s*\{")
_LITERAL_ESCAPE_RE = re.compile(r"\\(?:n|r|t)")

# Malformed syntax detectors (checked on spans outside valid extracted tokens)
_MALFORMED_PRINTF_RE = re.compile(
    r"%(?:\d+\$(?![#0\-+]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrsba@])|\([^)\n]*\)(?![#0\-+]?(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrsba@])|\([^)\n]*$)"
)
_MALFORMED_DOLLAR_BRACE_RE = re.compile(r"\$\{[^}\n]*$")
_MALFORMED_HTML_UNCLOSED_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9_:-]*(?:=[^\s<>]*)?(?=[^<>]*(?:$|<))")


@dataclass(frozen=True, slots=True)
class Token:
    """One extracted placeholder, variable, escape, or inline tag."""

    kind: str
    text: str
    start: int
    end: int
    canonical: str
    positional: bool = False
    tag_name: str = ""
    tag_role: str = ""  # "", "open", "close", "void"
    icu_scope: Tuple[str, str] = ()  # (icu_canonical, branch_key) when inside an ICU branch


def _normalize_format(fmt: str = "") -> str:
    return str(fmt or "").strip().lower().lstrip(".")


def _parse_icu_at(
    text: str,
    start: int,
) -> Optional[Tuple[int, str, str, Tuple[str, ...], List[Tuple[int, int]]]]:
    """Parse an ICU MessageFormat block starting at ``start``.

    Returns ``(end, var_name, icu_type, branch_keys, branch_body_spans)`` or
    ``None`` if ``text[start:]`` is not a valid ICU block.
    """
    m = _ICU_HEAD_RE.match(text, start)
    if m is None:
        return None
    var_name = m.group("var")
    icu_type = m.group("type")
    if icu_type not in _ICU_TYPES:
        return None

    pos = m.end()
    n = len(text)
    branch_keys: List[str] = []
    body_spans: List[Tuple[int, int]] = []

    while pos < n:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            return None
        if text[pos] == "}":
            if not branch_keys:
                return None
            if icu_type in ("plural", "selectordinal"):
                for k in branch_keys:
                    if not (k in _ICU_PLURAL_KEYWORDS or (k.startswith("=") and k[1:].isdigit())):
                        return None
                if "other" not in branch_keys:
                    return None
            elif icu_type == "select":
                if "other" not in branch_keys:
                    return None
            return pos + 1, var_name, icu_type, tuple(branch_keys), body_spans

        # Handle optional plural offset:N before branches
        if icu_type in ("plural", "selectordinal") and not branch_keys:
            m_off = re.match(r"offset\s*:\s*\d+", text[pos:])
            if m_off:
                pos += m_off.end()
                continue

        mk = _ICU_BRANCH_KEY_RE.match(text, pos)
        if mk is None:
            return None
        bkey = mk.group(1)
        body_start = mk.end()
        depth = 1
        i = body_start
        while i < n and depth > 0:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth != 0:
            return None
        branch_keys.append(bkey)
        body_spans.append((body_start, i))
        pos = i + 1
    return None


def _scan_tokens(
    text: str,
    fmt: str,
    base_offset: int = 0,
    icu_scope: Tuple[str, str] = (),
) -> List[Token]:
    norm_fmt = _normalize_format(fmt)
    is_renpy = norm_fmt in _RENPY_FORMATS
    tokens: List[Token] = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]

        # 1. Backslash escapes (\n, \r, \t; skip \\ escaped backslash pair)
        if ch == "\\":
            if i + 1 < n and text[i + 1] == "\\":
                i += 2
                continue
            m_esc = _LITERAL_ESCAPE_RE.match(text, i)
            if m_esc:
                raw = m_esc.group(0)
                tokens.append(
                    Token(
                        kind="escape",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_esc.end(),
                        canonical=raw,
                    )
                )
                i = m_esc.end()
                continue
            i += 1
            continue

        # 2. Curly-brace family: {{mustache}}, ICU, Ren'Py tags, {name}/{0}/{0:N2}
        if ch == "{":
            # 2a. Mustache {{name}} (aligned with translation_planner)
            m_m = _MUSTACHE_RE.match(text, i)
            if m_m:
                raw = m_m.group(0)
                inner = raw[2:-2].strip()
                tokens.append(
                    Token(
                        kind="mustache",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_m.end(),
                        canonical=f"{{{{{inner}}}}}",
                    )
                )
                i = m_m.end()
                continue

            # 2b. ICU MessageFormat {count, plural, one {...} other {...}}
            icu = _parse_icu_at(text, i)
            if icu is not None:
                icu_end, var_name, icu_type, bkeys, body_spans = icu
                if icu_type in ("plural", "selectordinal"):
                    exact_keys = sorted(k for k in bkeys if k.startswith("="))
                    canon = f"icu:{var_name}:{icu_type}:{','.join(exact_keys)}"
                else:
                    canon = f"icu:{var_name}:{icu_type}:{','.join(sorted(bkeys))}"
                tokens.append(
                    Token(
                        kind="icu",
                        text=f"{{{var_name}, {icu_type}, {', '.join(bkeys)}}}",
                        start=base_offset + i,
                        end=base_offset + icu_end,
                        canonical=canon,
                        icu_scope=icu_scope,
                    )
                )
                # Recursively scan inner branch text for nested placeholders/tags
                for bkey, (bs, be) in zip(bkeys, body_spans):
                    branch_tokens = _scan_tokens(
                        text[bs:be],
                        norm_fmt,
                        base_offset=base_offset + bs,
                        icu_scope=(canon, bkey),
                    )
                    tokens.extend(branch_tokens)
                i = icu_end
                continue

            # 2c. Ren'Py tags {b}, {/b}, {color=#fff}, {/color}, {w}, ...
            if is_renpy:
                m_rt = _RENPY_TAG_RE.match(text, i)
                if m_rt:
                    tname = m_rt.group("name").lower()
                    is_close = bool(m_rt.group("close"))
                    if tname in _RENPY_PAIRED_TAGS or tname in _RENPY_VOID_TAGS:
                        raw = m_rt.group(0)
                        if tname in _RENPY_VOID_TAGS and not is_close:
                            role = "void"
                        else:
                            role = "close" if is_close else "open"
                        tokens.append(
                            Token(
                                kind="renpy_tag",
                                text=raw,
                                start=base_offset + i,
                                end=base_offset + m_rt.end(),
                                canonical=raw,
                                tag_name=f"rpy:{tname}",
                                tag_role=role,
                            )
                        )
                        i = m_rt.end()
                        continue

            # 2d. Named / positional / formatted brace variables {name}, {0}, {0:N2}
            m_b = _BRACE_VAR_RE.match(text, i)
            if m_b:
                raw = m_b.group(0)
                inner = raw[1:-1].strip()
                tokens.append(
                    Token(
                        kind="brace_var",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_b.end(),
                        canonical=f"{{{inner}}}",
                    )
                )
                i = m_b.end()
                continue

            i += 1
            continue

        # 3. Printf family: %%, %(name)s, %1$s, %s/%d
        if ch == "%":
            m_pe = _PRINTF_ESCAPE_RE.match(text, i)
            if m_pe:
                tokens.append(
                    Token(
                        kind="printf_escape",
                        text="%%",
                        start=base_offset + i,
                        end=base_offset + m_pe.end(),
                        canonical="%%",
                    )
                )
                i = m_pe.end()
                continue

            m_pn = _PRINTF_NAMED_RE.match(text, i)
            if m_pn:
                raw = m_pn.group(0)
                tokens.append(
                    Token(
                        kind="printf_named",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_pn.end(),
                        canonical=raw,
                    )
                )
                i = m_pn.end()
                continue

            m_pi = _PRINTF_INDEXED_RE.match(text, i)
            if m_pi:
                raw = m_pi.group(0)
                tokens.append(
                    Token(
                        kind="printf_indexed",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_pi.end(),
                        canonical=raw,
                    )
                )
                i = m_pi.end()
                continue

            m_pp = _PRINTF_POS_RE.match(text, i)
            if m_pp:
                # Guard against glued percentage like "50%off"
                prev_digit = i > 0 and text[i - 1].isdigit()
                next_alpha = m_pp.end() < n and text[m_pp.end()].isalpha()
                if not (prev_digit and next_alpha):
                    raw = m_pp.group(0)
                    tokens.append(
                        Token(
                            kind="printf_positional",
                            text=raw,
                            start=base_offset + i,
                            end=base_offset + m_pp.end(),
                            canonical=raw,
                            positional=True,
                        )
                    )
                    i = m_pp.end()
                    continue
            i += 1
            continue

        # 4. Dollar family: ${name}, $name (never $5 / $100)
        if ch == "$":
            m_db = _DOLLAR_BRACE_RE.match(text, i)
            if m_db:
                raw = m_db.group(0)
                tokens.append(
                    Token(
                        kind="dollar_brace",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_db.end(),
                        canonical=raw,
                    )
                )
                i = m_db.end()
                continue
            m_dv = _DOLLAR_VAR_RE.match(text, i)
            if m_dv:
                raw = m_dv.group(0)
                tokens.append(
                    Token(
                        kind="dollar_var",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_dv.end(),
                        canonical=raw,
                    )
                )
                i = m_dv.end()
                continue
            i += 1
            continue

        # 5. Ren'Py [name] interpolation (ONLY in rpy / renpy format!)
        if ch == "[" and is_renpy:
            if i + 1 < n and text[i + 1] == "[":
                # Escaped literal "[[" in Ren'Py
                i += 2
                continue
            m_rv = _RENPY_VAR_RE.match(text, i)
            if m_rv:
                raw = m_rv.group(0)
                tokens.append(
                    Token(
                        kind="renpy_var",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_rv.end(),
                        canonical=raw,
                    )
                )
                i = m_rv.end()
                continue
            i += 1
            continue

        # 6. HTML / rich-text tags (<color=#fff>, </color>, <br>, <b>, </b>)
        if ch == "<":
            m_hc = _HTML_CLOSE_TAG_RE.match(text, i)
            if m_hc:
                raw = m_hc.group(0)
                tname = m_hc.group("name").lower()
                tokens.append(
                    Token(
                        kind="html_tag",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_hc.end(),
                        canonical=f"</{tname}>",
                        tag_name=f"html:{tname}",
                        tag_role="close",
                    )
                )
                i = m_hc.end()
                continue
            m_ho = _HTML_OPEN_TAG_RE.match(text, i)
            if m_ho:
                raw = m_ho.group(0)
                tname = m_ho.group("name").lower()
                is_void = bool(m_ho.group("self")) or tname in _HTML_VOID_TAGS
                tokens.append(
                    Token(
                        kind="html_tag",
                        text=raw,
                        start=base_offset + i,
                        end=base_offset + m_ho.end(),
                        canonical=raw,
                        tag_name=f"html:{tname}",
                        tag_role="void" if is_void else "open",
                    )
                )
                i = m_ho.end()
                continue
            i += 1
            continue

        i += 1

    if icu_scope:
        tokens = [
            Token(
                kind=t.kind,
                text=t.text,
                start=t.start,
                end=t.end,
                canonical=t.canonical,
                positional=t.positional,
                tag_name=t.tag_name,
                tag_role=t.tag_role,
                icu_scope=t.icu_scope or icu_scope,
            )
            for t in tokens
        ]

    return tokens


def extract(text: str, fmt: str = "") -> List[Token]:
    """Extract all protected variables, escapes, and inline tags from *text*."""
    if not text:
        return []
    return _scan_tokens(str(text), fmt)


def _check_tag_nesting(tokens: Sequence[Token]) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    stack: List[Token] = []
    for tok in tokens:
        if tok.tag_role == "open":
            stack.append(tok)
        elif tok.tag_role == "close":
            if not stack:
                issues.append({
                    "code": "tag_unmatched_close",
                    "kind": tok.kind,
                    "token": tok.text,
                    "start": tok.start,
                    "end": tok.end,
                })
            elif stack[-1].tag_name == tok.tag_name:
                stack.pop()
            else:
                # Check if matching open exists deeper on stack -> improper nesting!
                match_idx = None
                for idx in range(len(stack) - 1, -1, -1):
                    if stack[idx].tag_name == tok.tag_name:
                        match_idx = idx
                        break
                if match_idx is not None:
                    issues.append({
                        "code": "tag_nesting",
                        "kind": tok.kind,
                        "token": tok.text,
                        "start": tok.start,
                        "end": tok.end,
                    })
                    stack.pop(match_idx)
                else:
                    issues.append({
                        "code": "tag_unmatched_close",
                        "kind": tok.kind,
                        "token": tok.text,
                        "start": tok.start,
                        "end": tok.end,
                    })
    for unclosed in stack:
        issues.append({
            "code": "tag_unclosed",
            "kind": unclosed.kind,
            "token": unclosed.text,
            "start": unclosed.start,
            "end": unclosed.end,
        })
    return issues


def _detect_malformed_syntax(
    target: str,
    target_tokens: Sequence[Token],
    source_tokens: Sequence[Token],
    fmt: str,
) -> List[Dict[str, Any]]:
    """Detect syntactically broken placeholders/tags in *target* outside valid tokens."""
    issues: List[Dict[str, Any]] = []
    norm_fmt = _normalize_format(fmt)
    is_renpy = norm_fmt in _RENPY_FORMATS
    src_kinds = {t.kind for t in source_tokens}

    # Mask valid token spans with spaces so valid tokens don't trigger malformed checks.
    # For ICU tokens, mask the entire ICU span since inner spans were already parsed.
    chars = list(target)
    for tok in target_tokens:
        for idx in range(max(0, tok.start), min(len(chars), tok.end)):
            chars[idx] = " "
    masked = "".join(chars)

    # 1. Broken mustache / brace / ICU syntax (unbalanced or broken { / })
    if src_kinds & {"brace_var", "mustache", "icu", "renpy_tag", "dollar_brace"} or "{{" in masked or "${" in masked:
        # Check for broken ICU attempt: "{ident, ..." that failed _parse_icu_at
        for m in re.finditer(r"\{[^{}\n]*,[^{}\n]*(?:\{.*\}|[^}\n]*)", masked):
            snippet = m.group(0).strip()
            if snippet:
                issues.append({
                    "code": "broken_icu" if "icu" in src_kinds else "malformed_brace",
                    "kind": "icu" if "icu" in src_kinds else "brace_var",
                    "token": snippet[:64],
                    "start": m.start(),
                    "end": m.end(),
                })
                # Blank it out so individual { / } don't double-report
                for idx in range(m.start(), m.end()):
                    chars[idx] = " "
        masked = "".join(chars)

        # Unclosed ${...
        for m in _MALFORMED_DOLLAR_BRACE_RE.finditer(masked):
            issues.append({
                "code": "malformed_dollar_brace",
                "kind": "dollar_brace",
                "token": m.group(0),
                "start": m.start(),
                "end": m.end(),
            })
            for idx in range(m.start(), m.end()):
                chars[idx] = " "
        masked = "".join(chars)

        # Stray or unbalanced braces (e.g. "{name", "name}", "{{name}", "{name}}")
        brace_stack: List[int] = []
        for idx, ch in enumerate(masked):
            if ch == "{":
                brace_stack.append(idx)
            elif ch == "}":
                if brace_stack:
                    open_i = brace_stack.pop()
                    frag = target[open_i : idx + 1]
                    code = "broken_icu" if ("," in frag and "icu" in src_kinds) else "malformed_brace"
                    kind = "icu" if code == "broken_icu" else "brace_var"
                    issues.append({
                        "code": code,
                        "kind": kind,
                        "token": frag[:64],
                        "start": open_i,
                        "end": idx + 1,
                    })
                else:
                    issues.append({
                        "code": "unmatched_close_brace",
                        "kind": "brace_var",
                        "token": "}",
                        "start": idx,
                        "end": idx + 1,
                    })
        for open_i in brace_stack:
            end_i = min(len(target), open_i + 32)
            # Clip at whitespace/newline for a clean token snippet
            m_frag = re.match(r"\{[^\s}\n]*", target[open_i:end_i])
            frag = m_frag.group(0) if m_frag else "{"
            issues.append({
                "code": "unclosed_brace",
                "kind": "brace_var",
                "token": frag,
                "start": open_i,
                "end": open_i + len(frag),
            })

    # 2. Broken printf placeholders (e.g. "%1$", "%(name)", "%(unclosed")
    for m in _MALFORMED_PRINTF_RE.finditer(masked):
        issues.append({
            "code": "malformed_printf",
            "kind": "printf_indexed" if "$" in m.group(0) else "printf_named",
            "token": m.group(0),
            "start": m.start(),
            "end": m.end(),
        })

    # 3. Broken Ren'Py [name interpolation (unclosed '[' or stray ']')
    if is_renpy:
        bracket_stack: List[int] = []
        idx = 0
        while idx < len(masked):
            if masked[idx : idx + 2] == "[[":
                idx += 2
                continue
            if masked[idx] == "[":
                bracket_stack.append(idx)
            elif masked[idx] == "]":
                if bracket_stack:
                    open_i = bracket_stack.pop()
                    issues.append({
                        "code": "malformed_renpy_var",
                        "kind": "renpy_var",
                        "token": target[open_i : idx + 1][:64],
                        "start": open_i,
                        "end": idx + 1,
                    })
                else:
                    issues.append({
                        "code": "unmatched_close_bracket",
                        "kind": "renpy_var",
                        "token": "]",
                        "start": idx,
                        "end": idx + 1,
                    })
            idx += 1
        for open_i in bracket_stack:
            m_frag = re.match(r"\[[^\s\]\n]*", target[open_i : open_i + 32])
            frag = m_frag.group(0) if m_frag else "["
            issues.append({
                "code": "unclosed_bracket",
                "kind": "renpy_var",
                "token": frag,
                "start": open_i,
                "end": open_i + len(frag),
            })

    # 4. Unclosed HTML / rich-text tag fragment (e.g. "<color=#fff" missing ">")
    if "html_tag" in src_kinds or "</" in masked:
        for m in _MALFORMED_HTML_UNCLOSED_RE.finditer(masked):
            issues.append({
                "code": "malformed_html_tag",
                "kind": "html_tag",
                "token": m.group(0),
                "start": m.start(),
                "end": m.end(),
            })

    return issues


def _compare_token_lists(
    src_tokens: Sequence[Token],
    tgt_tokens: Sequence[Token],
    missing: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
    malformed: List[Dict[str, Any]],
) -> None:
    # 1. Positional (unindexed) printf placeholders: order MUST be preserved
    src_pos = [t for t in src_tokens if t.positional]
    tgt_pos = [t for t in tgt_tokens if t.positional]
    src_pos_counts = collections.Counter(t.canonical for t in src_pos)
    tgt_pos_counts = collections.Counter(t.canonical for t in tgt_pos)

    if src_pos_counts == tgt_pos_counts:
        if [t.canonical for t in src_pos] != [t.canonical for t in tgt_pos]:
            for s_tok, t_tok in zip(src_pos, tgt_pos):
                if s_tok.canonical != t_tok.canonical:
                    malformed.append({
                        "code": "positional_order_changed",
                        "kind": t_tok.kind,
                        "token": t_tok.text,
                        "start": t_tok.start,
                        "end": t_tok.end,
                    })
                    break
    else:
        rem_tgt = collections.Counter(t.canonical for t in tgt_pos)
        for tok in src_pos:
            if rem_tgt[tok.canonical] > 0:
                rem_tgt[tok.canonical] -= 1
            else:
                missing.append({
                    "code": "missing",
                    "kind": tok.kind,
                    "token": tok.text,
                    "start": tok.start,
                    "end": tok.end,
                })
        rem_src = collections.Counter(t.canonical for t in src_pos)
        for tok in tgt_pos:
            if rem_src[tok.canonical] > 0:
                rem_src[tok.canonical] -= 1
            else:
                extra.append({
                    "code": "extra",
                    "kind": tok.kind,
                    "token": tok.text,
                    "start": tok.start,
                    "end": tok.end,
                })

    # 2. Reorderable tokens (named/indexed variables, escapes, ICU, tags): multiset comparison
    src_reord = [t for t in src_tokens if not t.positional]
    tgt_reord = [t for t in tgt_tokens if not t.positional]

    rem_tgt_r = collections.Counter((t.kind, t.canonical) for t in tgt_reord)
    for tok in src_reord:
        k = (tok.kind, tok.canonical)
        if rem_tgt_r[k] > 0:
            rem_tgt_r[k] -= 1
        else:
            missing.append({
                "code": "missing",
                "kind": tok.kind,
                "token": tok.text,
                "start": tok.start,
                "end": tok.end,
            })

    rem_src_r = collections.Counter((t.kind, t.canonical) for t in src_reord)
    for tok in tgt_reord:
        k = (tok.kind, tok.canonical)
        if rem_src_r[k] > 0:
            rem_src_r[k] -= 1
        else:
            extra.append({
                "code": "extra",
                "kind": tok.kind,
                "token": tok.text,
                "start": tok.start,
                "end": tok.end,
            })


def compare(source: str, target: str, fmt: str = "") -> Dict[str, Any]:
    """Compare placeholders and tags between *source* and *target*.

    Returns a JSON-serializable dict with keys ``ok``, ``missing``, ``extra``,
    and ``malformed``.  Every entry contains only ASCII ``code``, ``kind``,
    ``token``, ``start``, and ``end`` (zero prose sentences).
    """
    src_text = str(source or "")
    tgt_text = str(target or "")
    src_tokens = extract(src_text, fmt)
    tgt_tokens = extract(tgt_text, fmt)

    missing: List[Dict[str, Any]] = []
    extra: List[Dict[str, Any]] = []
    malformed: List[Dict[str, Any]] = []

    # 1. Compare top-level tokens (including ICU block headers themselves)
    src_top = [t for t in src_tokens if not t.icu_scope]
    tgt_top = [t for t in tgt_tokens if not t.icu_scope]
    _compare_token_lists(src_top, tgt_top, missing, extra, malformed)

    # 2. Compare inner tokens inside matched ICU branches (language-aware branch count)
    src_icu_canons = {t.canonical for t in src_top if t.kind == "icu"}
    tgt_icu_canons = {t.canonical for t in tgt_top if t.kind == "icu"}
    shared_icus = src_icu_canons & tgt_icu_canons
    if shared_icus:
        src_by_icu: Dict[str, Dict[str, List[Token]]] = collections.defaultdict(lambda: collections.defaultdict(list))
        tgt_by_icu: Dict[str, Dict[str, List[Token]]] = collections.defaultdict(lambda: collections.defaultdict(list))
        for tok in src_tokens:
            if tok.icu_scope and tok.icu_scope[0] in shared_icus:
                src_by_icu[tok.icu_scope[0]][tok.icu_scope[1]].append(tok)
        for tok in tgt_tokens:
            if tok.icu_scope and tok.icu_scope[0] in shared_icus:
                tgt_by_icu[tok.icu_scope[0]][tok.icu_scope[1]].append(tok)

        # Also gather all declared branch keys per ICU in target so an empty branch missing a var is checked
        tgt_branch_keys: Dict[str, set[str]] = collections.defaultdict(set)
        for tok in tgt_top:
            if tok.kind == "icu" and tok.canonical in shared_icus:
                icu = _parse_icu_at(tgt_text, tok.start)
                if icu is not None:
                    tgt_branch_keys[tok.canonical].update(icu[3])

        for icu_canon in sorted(shared_icus):
            s_branches = src_by_icu.get(icu_canon, {})
            t_branches = tgt_by_icu.get(icu_canon, {})
            for bkey in sorted(tgt_branch_keys.get(icu_canon, set())):
                ref_src = s_branches[bkey] if bkey in s_branches else s_branches.get("other", [])
                cur_tgt = t_branches.get(bkey, [])
                _compare_token_lists(ref_src, cur_tgt, missing, extra, malformed)

    # 3. Paired tag nesting & balance check in target
    malformed.extend(_check_tag_nesting(tgt_tokens))

    # 4. Syntactically broken variables / tags in target
    malformed.extend(_detect_malformed_syntax(tgt_text, tgt_tokens, src_tokens, fmt))

    ok = not missing and not extra and not malformed
    return {
        "ok": ok,
        "missing": missing,
        "extra": extra,
        "malformed": malformed,
    }


def strip_protected(text: str, fmt: str = "") -> str:
    """Return *text* with all protected variables and inline tags removed (for length checks).

    For ICU MessageFormat expressions, removes the ICU wrapper/keywords while
    keeping the translatable branch text intact.
    """
    if not text:
        return ""
    tokens = extract(text, fmt)
    if not tokens:
        return text
    # Mask non-ICU tokens directly; for ICU tokens, mask only the header/keywords/braces
    keep = [True] * len(text)
    for tok in tokens:
        if tok.kind == "icu":
            icu = _parse_icu_at(text, tok.start)
            if icu is None:
                for idx in range(tok.start, tok.end):
                    keep[idx] = False
            else:
                icu_end, _var, _itype, _bkeys, body_spans = icu
                for idx in range(tok.start, icu_end):
                    keep[idx] = False
                for bs, be in body_spans:
                    for idx in range(bs, be):
                        keep[idx] = True
        else:
            for idx in range(tok.start, tok.end):
                keep[idx] = False
    # Re-mask nested non-ICU tokens inside ICU branch bodies
    for tok in tokens:
        if tok.kind != "icu":
            for idx in range(tok.start, tok.end):
                keep[idx] = False
    return "".join(ch for ch, flag in zip(text, keep) if flag)


__all__ = [
    "Token",
    "_PLANNER_PLACEHOLDER_RULES",
    "compare",
    "extract",
    "strip_protected",
]
