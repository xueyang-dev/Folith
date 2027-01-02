"""Column role suggestion, mapping validation, and visible character length checks (#1098).

- :func:`suggest` recommends column roles for CSV/TSV/XLSX tables using
  multilingual headers (ZH, EN, JA, DE, FR, ES) and light sample sanity checks,
  returning explicit ASCII reason codes and marking uncertain/ambiguous columns
  as ``"undecided"`` rather than guessing.
- :func:`validate` enforces structural mapping invariants: exactly one source
  column, target column distinct from source, and at most one role per column.
- :func:`length_issues` checks visible user-perceived character counts (UAX #29
  extended grapheme clusters: combining marks, Arabic diacritics, skin-tone and
  ZWJ emoji sequences, flags) after stripping protected variables/tags via
  :mod:`folith.tabular.protect`.  Strictly read-only; never mutates targets.
"""
from __future__ import annotations

import collections
import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .common import Entry
from .protect import strip_protected

ROLES: Tuple[str, ...] = (
    "id",
    "source",
    "target",
    "comment",
    "max_length",
    "context",
    "ignore",
    "undecided",
)
_ASSIGNABLE_ROLES = frozenset(ROLES) - {"undecided"}
_SINGLETON_AMBIGUITY_ROLES = frozenset({"id", "source", "target", "max_length"})

_SEP_RE = re.compile(r"[\s_\-./\\:：()（）\[\]【】]+")
_POS_INT_RE = re.compile(r"^\s*\d+\s*$")

# Multilingual header lexicons (normalized lowercase space-separated & compact forms)
_HEADER_ROLE_LEXICON: Dict[str, frozenset[str]] = {
    "id": frozenset({
        # English
        "id", "key", "string id", "str id", "msg id", "msgid", "text id",
        "entry id", "identifier", "uid", "code", "resource id", "loc id",
        "label id", "key id", "ref", "reference", "string key", "text key",
        # Chinese
        "编号", "序号", "键", "键名", "词条编号", "词条id", "词条 id", "条目编号",
        "条目id", "条目 id", "标识", "标识符", "代码", "主键", "文本id", "文本 id",
        # Japanese
        "キー", "番号", "識別子", "文字列id", "文字列 id", "テキストid", "テキスト id",
        # German
        "schlüssel", "schluessel", "kennung", "nummer", "text id", "eintrags id", "bezeichner",
        # French
        "clé", "cle", "identifiant", "numéro", "numero", "code texte", "référence", "reference",
        # Spanish
        "clave", "identificador", "número", "numero", "código", "codigo", "referencia",
    }),
    "source": frozenset({
        # English
        "source", "source text", "source string", "src", "original",
        "original text", "base", "base text", "master", "source content",
        # Chinese
        "原文", "源文", "源文本", "原始文本", "原文本", "待译文本", "待翻译", "源字符串",
        # Japanese
        "ソース", "ソーステキスト", "元テキスト", "翻訳元", "原文テキスト",
        # German
        "quelle", "quelltext", "originaltext", "ausgangstext",
        # French
        "texte source", "texte original", "source texte",
        # Spanish
        "origen", "texto origen", "texto fuente", "fuente", "texto original",
    }),
    "target": frozenset({
        # English
        "target", "target text", "target string", "translation", "translated",
        "translated text", "tgt", "msgstr", "localized", "localized text",
        # Chinese
        "译文", "目标", "目标文", "目标文本", "翻译", "翻译文本", "译本", "本地化文本",
        # Japanese
        "訳文", "翻訳", "翻訳文", "ターゲット", "ターゲットテキスト", "翻訳先",
        # German
        "ziel", "zieltext", "übersetzung", "uebersetzung",
        # French
        "cible", "texte cible", "traduction", "texte traduit",
        # Spanish
        "destino", "texto destino", "traducción", "traduccion", "texto traducido",
    }),
    "comment": frozenset({
        # English
        "comment", "comments", "note", "notes", "remark", "remarks", "memo",
        "translator note", "translator notes", "t note", "description", "hint",
        "dev comment", "developer note",
        # Chinese
        "注释", "备注", "说明", "批注", "译注", "翻译说明", "提示", "描述",
        # Japanese
        "コメント", "注釈", "備考", "メモ", "翻訳メモ", "説明", "補足",
        # German
        "kommentar", "kommentare", "notiz", "notizen", "anmerkung", "anmerkungen",
        "bemerkung", "hinweis", "beschreibung",
        # French
        "commentaire", "commentaires", "remarque", "remarques", "note traducteur",
        # Spanish
        "comentario", "comentarios", "nota", "notas", "observación", "observacion",
        "observaciones", "descripción", "descripcion",
    }),
    "max_length": frozenset({
        # English
        "max length", "maxlen", "max len", "max chars", "max char", "char limit",
        "character limit", "length limit", "maxlength", "max characters",
        "char max", "chars limit", "max width chars",
        # Chinese
        "长度上限", "字数上限", "最大长度", "最大字数", "字符上限", "字数限制",
        "长度限制", "字符限制", "最大字符数",
        # Japanese
        "最大文字数", "文字数上限", "文字数制限", "最大長", "文字制限",
        # German
        "maximale länge", "maximale laenge", "max länge", "max laenge",
        "zeichenlimit", "maximallänge", "maximallaenge", "längenlimit",
        "laengenlimit", "zeichenbegrenzung", "max zeichen",
        # French
        "longueur max", "longueur maximale", "limite de caractères",
        "limite de caracteres", "limite caractères", "limite caracteres",
        "max caractères", "max caracteres", "nb max caractères", "nb max caracteres",
        # Spanish
        "longitud máxima", "longitud maxima", "límite de caracteres",
        "limite de caracteres", "máximo de caracteres", "maximo de caracteres",
        "max caracteres", "límite longitud", "limite longitud",
    }),
    "context": frozenset({
        # English
        "context", "ctx", "msgctxt", "screen", "scene", "location", "speaker",
        "character", "ui location", "module", "section", "category", "group",
        "usage", "dialog", "dialogue",
        # Chinese
        "上下文", "语境", "场景", "界面位置", "位置", "说话人", "角色", "模块", "分组", "分类",
        # Japanese
        "コンテキスト", "文脈", "場面", "シーン", "話者", "キャラ", "キャラクター", "画面",
        # German
        "kontext", "zusammenhang", "szene", "sprecher", "bildschirm", "bereich",
        # French
        "contexte", "scène", "scene", "écran", "ecran", "locuteur", "personnage",
        # Spanish
        "contexto", "escena", "pantalla", "hablante", "personaje", "ubicación", "ubicacion",
    }),
    "ignore": frozenset({
        # English
        "ignore", "skip", "status", "state", "approved", "reviewed", "owner",
        "author", "assignee", "updated at", "created at", "timestamp", "date",
        "version", "tags", "priority", "do not translate", "dnt", "lock", "locked",
        # Chinese
        "忽略", "跳过", "状态", "审核状态", "负责人", "作者", "更新时间", "创建时间",
        "日期", "版本", "标签", "优先级", "锁定", "不翻译",
        # Japanese
        "無視", "スキップ", "ステータス", "状態", "担当者", "更新日時", "作成日時", "バージョン",
        # German
        "ignorieren", "überspringen", "ueberspringen", "status", "zustand",
        "autor", "datum", "version", "gesperrt",
        # French
        "ignorer", "statut", "état", "etat", "auteur", "date", "version", "verrouillé", "verrouille",
        # Spanish
        "ignorar", "omitir", "estado", "autor", "fecha", "versión", "version", "bloqueado",
    }),
}

# Language-only headers (e.g. "en", "en-US", "zh-CN", "ja", "de", "fr", "es")
_LANG_HEADER_RE = re.compile(
    r"^(?:en|zh|ja|jp|de|fr|es|ko|kr|ru|ar|pt|it|nl|pl|tr|vi|th|id|sv|da|fi|nb|cs|hu|ro|uk|he|hi)"
    r"(?:[\-_][a-z]{2,4})?$"
    r"|^(?:english|chinese|simplified chinese|traditional chinese|japanese|german|french|spanish|"
    r"中文|简体中文|繁体中文|英文|英语|日文|日语|德文|德语|法文|法语|西班牙文|西班牙语|"
    r"日本語|英語|中国語|deutsch|englisch|français|francais|anglais|español|espanol|inglés|ingles)$",
    re.IGNORECASE,
)


def _normalize_header(raw: Any) -> Tuple[str, str]:
    text = unicodedata.normalize("NFKC", str(raw or "")).strip().lower()
    if not text:
        return "", ""
    spaced = _SEP_RE.sub(" ", text).strip()
    compact = spaced.replace(" ", "")
    return spaced, compact


def _lookup_lexicon_role(spaced: str, compact: str) -> Optional[str]:
    if not spaced:
        return None
    for role, words in _HEADER_ROLE_LEXICON.items():
        if spaced in words or compact in words:
            return role
    return None


def _column_samples(sample_rows: Sequence[Sequence[Any]], col_idx: int) -> List[str]:
    vals: List[str] = []
    for row in sample_rows:
        if col_idx < len(row):
            v = str(row[col_idx] if row[col_idx] is not None else "").strip()
            vals.append(v)
    return vals


def suggest(
    headers: Optional[Sequence[Any]],
    sample_rows: Sequence[Sequence[Any]] = (),
) -> List[Dict[str, Any]]:
    """Suggest a role and reason code for each column without guessing on ambiguity."""
    rows_list = list(sample_rows or ())
    max_row_cols = max((len(r) for r in rows_list), default=0)

    if headers is None or len(headers) == 0:
        # No header row supplied: never guess roles from content alone; mark empty cols ignore, others undecided
        out: List[Dict[str, Any]] = []
        for idx in range(max_row_cols):
            vals = _column_samples(rows_list, idx)
            if not any(vals):
                out.append({
                    "index": idx,
                    "header": "",
                    "role": "ignore",
                    "reason": "empty_column",
                })
            else:
                out.append({
                    "index": idx,
                    "header": "",
                    "role": "undecided",
                    "reason": "missing_header",
                })
        return out

    col_count = max(len(headers), max_row_cols)
    raw_headers = [
        str(headers[i] if i < len(headers) and headers[i] is not None else "")
        for i in range(col_count)
    ]
    norm_headers = [_normalize_header(h) for h in raw_headers]

    # Count duplicate non-empty normalized headers
    header_counts = collections.Counter(sp for sp, _cp in norm_headers if sp)

    suggestions: List[Dict[str, Any]] = []
    lang_columns: List[int] = []

    for idx in range(col_count):
        raw_h = raw_headers[idx]
        spaced, compact = norm_headers[idx]
        vals = _column_samples(rows_list, idx)
        non_empty_vals = [v for v in vals if v]

        if not spaced:
            if not non_empty_vals:
                suggestions.append({
                    "index": idx,
                    "header": raw_h,
                    "role": "ignore",
                    "reason": "empty_column",
                })
            else:
                suggestions.append({
                    "index": idx,
                    "header": raw_h,
                    "role": "undecided",
                    "reason": "missing_header",
                })
            continue

        if header_counts[spaced] > 1:
            suggestions.append({
                "index": idx,
                "header": raw_h,
                "role": "undecided",
                "reason": "duplicate_header",
            })
            continue

        role = _lookup_lexicon_role(spaced, compact)
        if role is not None:
            # Sanity-check max_length column values when sample data is present
            if role == "max_length" and non_empty_vals:
                if not all(_POS_INT_RE.match(v) for v in non_empty_vals):
                    suggestions.append({
                        "index": idx,
                        "header": raw_h,
                        "role": "undecided",
                        "reason": "header_value_mismatch",
                    })
                    continue
            suggestions.append({
                "index": idx,
                "header": raw_h,
                "role": role,
                "reason": "header_match",
            })
            continue

        # Language-name header (e.g. "en", "zh-CN", "ja", "Deutsch", "Français")
        if _LANG_HEADER_RE.match(spaced) or _LANG_HEADER_RE.match(raw_h.strip()):
            lang_columns.append(idx)
            suggestions.append({
                "index": idx,
                "header": raw_h,
                "role": "undecided",
                "reason": "language_header_pending",
            })
            continue

        # Unrecognized header: empty column -> ignore; non-empty -> undecided (never guess)
        if not non_empty_vals:
            suggestions.append({
                "index": idx,
                "header": raw_h,
                "role": "ignore",
                "reason": "empty_column",
            })
        else:
            suggestions.append({
                "index": idx,
                "header": raw_h,
                "role": "undecided",
                "reason": "unrecognized_header",
            })

    # Resolve language-only headers cleanly without guessing direction:
    # - If an explicit "source" column already exists, language columns are "target" candidates.
    # - If no explicit "source" exists and there are >=2 language columns where EXACTLY ONE is filled
    #   and the rest are empty (classic untranslated localization sheet), assign filled -> source, empty -> target.
    # - Otherwise keep them "undecided" with reason "ambiguous_language_direction".
    if lang_columns:
        has_explicit_source = any(s["role"] == "source" for s in suggestions)
        has_explicit_target = any(s["role"] == "target" for s in suggestions)
        if has_explicit_source and not has_explicit_target:
            for c_idx in lang_columns:
                suggestions[c_idx]["role"] = "target"
                suggestions[c_idx]["reason"] = "header_lang_target"
        elif not has_explicit_source and not has_explicit_target and len(lang_columns) >= 2 and rows_list:
            filled = [c for c in lang_columns if any(_column_samples(rows_list, c))]
            empty = [c for c in lang_columns if c not in filled]
            if len(filled) == 1 and empty:
                suggestions[filled[0]]["role"] = "source"
                suggestions[filled[0]]["reason"] = "header_lang_filled_source"
                for c_idx in empty:
                    suggestions[c_idx]["role"] = "target"
                    suggestions[c_idx]["reason"] = "header_lang_empty_target"
            else:
                for c_idx in lang_columns:
                    suggestions[c_idx]["reason"] = "ambiguous_language_direction"
        else:
            for c_idx in lang_columns:
                suggestions[c_idx]["reason"] = "ambiguous_language_direction"

    # If multiple distinct columns collided on a singleton role (e.g. both "Source" and "Original"),
    # do NOT guess one—mark all colliding columns "undecided".
    for singleton in _SINGLETON_AMBIGUITY_ROLES:
        matching = [s for s in suggestions if s["role"] == singleton]
        if len(matching) > 1:
            for s in matching:
                s["role"] = "undecided"
                s["reason"] = f"ambiguous_{singleton}"

    return suggestions


def validate(
    mapping: Union[
        Mapping[int, str],
        Mapping[str, Any],
        Sequence[Mapping[str, Any]],
    ],
) -> Dict[str, Any]:
    """Validate a column role mapping.

    Accepts:
    - ``{col_index: role}`` (e.g. ``{0: "id", 1: "source", 2: "target"}``)
    - ``{role: col_index | [col_index, ...]}`` (e.g. ``{"source": 1, "target": 2}``)
    - ``[{"index": col_index, "role": role}, ...]`` (direct output of :func:`suggest`)

    Enforces:
    1. Exactly one ``"source"`` column.
    2. ``"target"`` column(s) must not equal the ``"source"`` column.
    3. No column may hold two roles.
    """
    pairs: List[Tuple[int, str]] = []
    errors: List[Dict[str, Any]] = []

    if isinstance(mapping, Mapping):
        keys = list(mapping.keys())
        if keys and all(isinstance(k, str) for k in keys):
            # Role -> column index (or list of column indices)
            for role, cols in mapping.items():
                if cols is None:
                    continue
                if isinstance(cols, (list, tuple, set)):
                    for col in cols:
                        if isinstance(col, bool) or not isinstance(col, int) or col < 0:
                            errors.append({"code": "invalid_column_index", "role": role, "column": col})
                        else:
                            pairs.append((col, role))
                elif isinstance(cols, bool) or not isinstance(cols, int) or cols < 0:
                    errors.append({"code": "invalid_column_index", "role": role, "column": cols})
                else:
                    pairs.append((cols, role))
        else:
            # Column index -> role
            for col, role in mapping.items():
                if isinstance(col, bool) or not isinstance(col, int) or col < 0:
                    errors.append({"code": "invalid_column_index", "column": col})
                    continue
                pairs.append((col, str(role or "")))
    elif isinstance(mapping, Sequence) and not isinstance(mapping, (str, bytes)):
        for item in mapping:
            if not isinstance(item, Mapping):
                errors.append({"code": "invalid_mapping_entry"})
                continue
            col = item.get("index")
            role = str(item.get("role") or "")
            if isinstance(col, bool) or not isinstance(col, int) or col < 0:
                errors.append({"code": "invalid_column_index", "column": col})
                continue
            pairs.append((col, role))
    else:
        return {"ok": False, "errors": [{"code": "invalid_mapping_type"}]}

    roles_by_col: Dict[int, List[str]] = collections.defaultdict(list)
    cols_by_role: Dict[str, List[int]] = collections.defaultdict(list)

    for col, role in pairs:
        if role == "undecided":
            continue
        if role not in _ASSIGNABLE_ROLES:
            errors.append({"code": "unknown_role", "column": col, "role": role})
            continue
        roles_by_col[col].append(role)
        cols_by_role[role].append(col)

    # 1. Source column must be exactly one
    source_cols = cols_by_role.get("source", [])
    if len(source_cols) == 0:
        errors.append({"code": "missing_source_column"})
    elif len(source_cols) > 1:
        errors.append({"code": "multiple_source_columns", "columns": sorted(source_cols)})

    # 2. Target column must not equal source column
    source_set = set(source_cols)
    for t_col in cols_by_role.get("target", []):
        if t_col in source_set:
            errors.append({"code": "target_equals_source", "column": t_col})

    # 3. No column may have two (or more) roles
    for col, col_roles in sorted(roles_by_col.items()):
        if len(col_roles) > 1:
            errors.append({
                "code": "duplicate_column_role",
                "column": col,
                "roles": list(col_roles),
            })

    return {"ok": not errors, "errors": errors}


# ---------------------------------------------------------------------------
# UAX #29 Extended Grapheme Cluster counter (zero external dependencies)
# ---------------------------------------------------------------------------

def _is_regional_indicator(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def _is_grapheme_extend(ch: str, cp: int) -> bool:
    if cp in (0xFE0E, 0xFE0F, 0x200C):
        return True
    if 0x1F3FB <= cp <= 0x1F3FF:  # Emoji Fitzpatrick skin-tone modifiers
        return True
    if 0xE0020 <= cp <= 0xE007F:  # Emoji subdivision tag characters
        return True
    if 0xE0100 <= cp <= 0xE01EF:  # Variation selectors supplement
        return True
    cat = unicodedata.category(ch)
    return cat in ("Mn", "Mc", "Me")


def _is_control_or_newline(cp: int) -> bool:
    return cp in (0x0A, 0x0D) or (0x00 <= cp <= 0x1F) or (0x7F <= cp <= 0x9F)


def grapheme_len(text: str) -> int:
    """Count user-perceived characters (extended grapheme clusters).

    Treats combining marks (e.g. Latin accents, Arabic diacritics), Fitzpatrick
    skin-tone modifiers, variation selectors, keycap sequences, ZWJ emoji
    sequences (e.g. family/profession emoji), regional-indicator flag pairs,
    and CRLF pairs each as a single character.
    """
    if not text:
        return 0
    count = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        cp = ord(ch)

        # CRLF counts as one cluster
        if cp == 0x0D and i + 1 < n and ord(text[i + 1]) == 0x0A:
            count += 1
            i += 2
            continue

        # Regional Indicator pair (flag emoji: e.g. 🇯🇵)
        if _is_regional_indicator(cp):
            count += 1
            i += 1
            if i < n and _is_regional_indicator(ord(text[i])):
                i += 1
            while i < n and _is_grapheme_extend(text[i], ord(text[i])):
                i += 1
            continue

        # Start a new grapheme cluster
        count += 1
        i += 1
        if _is_control_or_newline(cp):
            continue

        # Absorb trailing Extend characters and ZWJ-joined emoji sequences
        while i < n:
            nxt = text[i]
            ncp = ord(nxt)
            if _is_grapheme_extend(nxt, ncp):
                i += 1
                continue
            if ncp == 0x200D:  # Zero-Width Joiner
                i += 1
                if i < n and not _is_control_or_newline(ord(text[i])):
                    i += 1
                    continue
                break
            break

    return count


def visible_length(text: str, *, fmt: str = "") -> int:
    """Count visible user-perceived characters excluding protected variables and tags."""
    if not text:
        return 0
    stripped = strip_protected(str(text), fmt)
    return grapheme_len(stripped)


def _extract_entry_text_and_id(
    entry: Union[Entry, Mapping[str, Any]],
) -> Tuple[str, str, Optional[int]]:
    if isinstance(entry, Entry):
        meta_limit = entry.meta.get("max_length")
        limit = int(meta_limit) if isinstance(meta_limit, int) and not isinstance(meta_limit, bool) else None
        return entry.entry_id, entry.target, limit
    eid = str(entry.get("entry_id") if "entry_id" in entry else entry.get("id") or "")
    if "target" in entry:
        text = str(entry.get("target") or "")
    elif "text" in entry:
        text = str(entry.get("text") or "")
    else:
        text = str(entry.get("source") or "")
    raw_lim = entry.get("max_length")
    if raw_lim is None and isinstance(entry.get("meta"), Mapping):
        raw_lim = entry["meta"].get("max_length")
    limit = int(raw_lim) if isinstance(raw_lim, int) and not isinstance(raw_lim, bool) else None
    return eid, text, limit


def length_issues(
    entries: Sequence[Union[Entry, Mapping[str, Any]]],
    limits: Union[int, Mapping[str, int], None],
    *,
    fmt: str = "",
) -> List[Dict[str, Any]]:
    """Report entries whose visible character length exceeds their limit (read-only).

    Never modifies *entries* or any target string.  Variables and inline tags
    recognized by :mod:`folith.tabular.protect` are excluded from the length.
    """
    issues: List[Dict[str, Any]] = []
    for entry in entries:
        eid, text, meta_limit = _extract_entry_text_and_id(entry)
        if isinstance(limits, int) and not isinstance(limits, bool):
            limit: Optional[int] = limits
        elif isinstance(limits, Mapping):
            raw = limits.get(eid)
            limit = int(raw) if isinstance(raw, int) and not isinstance(raw, bool) else meta_limit
        else:
            limit = meta_limit

        if limit is None or limit < 0:
            continue

        vis_len = visible_length(text, fmt=fmt)
        if vis_len > limit:
            issues.append({
                "code": "exceeds_max_length",
                "entry_id": eid,
                "length": vis_len,
                "limit": limit,
                "excess": vis_len - limit,
            })
    return issues


__all__ = [
    "ROLES",
    "grapheme_len",
    "length_issues",
    "suggest",
    "validate",
    "visible_length",
]
