"""Model-family detection and the same-family review hint (#473).

Research on model judging shows that using the same model family for translation
and review can amplify its own bias.  This module is the pure, deterministic
part: map a provider/model pair to a family, decide whether translator and
reviewer share one, and pick a cross-family suggestion from the models the user
has already configured.  It never enforces anything and never changes defaults.

Unknown families return ``""`` and therefore never trigger a hint: guessing a
family from an unfamiliar name would turn a courtesy reminder into noise.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: Display names for the hint.  Proper names are not translated.
FAMILY_LABELS: Dict[str, str] = {
    "deepseek": "DeepSeek",
    "qwen": "Qwen",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google Gemini",
    "zhipu": "Zhipu GLM",
    "moonshot": "Moonshot Kimi",
    "mistral": "Mistral",
    "meta": "Meta Llama",
    "xai": "xAI Grok",
    "baidu": "Baidu ERNIE",
    "bytedance": "ByteDance",
    "minimax": "MiniMax",
    "tencent": "Tencent Hunyuan",
}


def _rule(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


#: (family, patterns).  The model identifier is matched before the provider, so
#: a relay called "OpenAI" carrying ``deepseek-v3`` is DeepSeek, while an
#: unknown model on the DeepSeek provider is still DeepSeek.  Boundaries keep
#: "qwen" from matching inside an unrelated word.
FAMILY_RULES: Tuple[Tuple[str, Tuple[re.Pattern[str], ...]], ...] = (
    ("deepseek", (_rule(r"(?<![a-z0-9])deep[-\s]?seek(?![a-z])"),)),
    ("qwen", (_rule(r"(?<![a-z0-9])(?:qwen|qwq|tongyi)(?![a-z])"),
              _rule(r"(?<![a-z0-9])dashscope(?![a-z])"))),
    ("anthropic", (_rule(r"(?<![a-z0-9])(?:anthropic|claude)(?![a-z])"),)),
    ("openai", (_rule(r"(?<![a-z0-9])gpt(?:-[a-z0-9.]+)?(?![a-z])"),
               _rule(r"(?<![a-z0-9])o[1-9](?![0-9])"),
               _rule(r"(?<![a-z0-9])openai(?![a-z0-9])"),
               _rule(r"(?<![a-z0-9])chatgpt(?![a-z])"))),
    ("google", (_rule(r"(?<![a-z0-9])(?:gemini|bard|palm)(?![a-z])"),)),
    ("zhipu", (_rule(r"(?<![a-z0-9])(?:glm|zhipu|chatglm|bigmodel)(?![a-z])"),)),
    ("moonshot", (_rule(r"(?<![a-z0-9])(?:kimi|moonshot)(?![a-z])"),)),
    ("mistral", (_rule(r"(?<![a-z0-9])(?:mistral|mixtral|codestral|pixtral)(?![a-z])"),)),
    ("meta", (_rule(r"(?<![a-z0-9])llama(?![a-z])"),
              _rule(r"(?<![a-z0-9])meta-llama(?![a-z])"))),
    ("xai", (_rule(r"(?<![a-z0-9])grok(?![a-z])"),
             _rule(r"(?<![a-z0-9])xai(?![a-z])"))),
    ("baidu", (_rule(r"(?<![a-z0-9])(?:ernie|wenxin)(?![a-z])"),)),
    ("bytedance", (_rule(r"(?<![a-z0-9])(?:doubao|seed-oss)(?![a-z])"),)),
    ("minimax", (_rule(r"(?<![a-z0-9])(?:minimax|abab)(?![a-z])"),)),
    ("tencent", (_rule(r"(?<![a-z0-9])hunyuan(?![a-z])"),)),
)


def _first_family(text: str) -> str:
    for family, patterns in FAMILY_RULES:
        if any(pattern.search(text) for pattern in patterns):
            return family
    return ""


def model_family(provider: str, model: str, base_url: str = "") -> str:
    """Return the normalized family key for one provider/model pair, or ``""``.

    Routing prefixes (``opencode-go/``, ``openrouter/anthropic/``), case and
    version suffixes do not matter.  The model name wins over the provider
    name; the endpoint is a last clue for relayed models.
    """
    identifier = str(model or "").strip()
    family = _first_family(identifier)
    if family:
        return family
    endpoint = str(base_url or "").strip()
    if endpoint:
        family = _first_family(re.sub(r"[/:._-]+", " ", endpoint))
        if family:
            return family
    return _first_family(str(provider or "").strip())


def family_label(family: str) -> str:
    """Human-readable family name (proper names stay untranslated)."""
    key = str(family or "").strip().casefold()
    return FAMILY_LABELS.get(key, key.title() if key else "")


def _target(value) -> Dict[str, str]:
    value = value if isinstance(value, dict) else {}
    return {
        "provider": str(value.get("provider") or ""),
        "model": str(value.get("model") or ""),
        "base_url": str(value.get("base_url") or ""),
    }


def same_family(translator, reviewer) -> bool:
    """Whether both sides are known and belong to the same family."""
    left, right = _target(translator), _target(reviewer)
    left_family = model_family(**left)
    right_family = model_family(**right)
    return bool(left_family and right_family and left_family == right_family)


def _candidate_family(candidate: Dict[str, Any]) -> str:
    return model_family(str(candidate.get("provider") or ""),
                        str(candidate.get("model") or ""),
                        str(candidate.get("base_url") or ""))


def configured_candidates(config) -> List[Dict[str, str]]:
    """Every model the user already configured, deduplicated.

    ``config`` is an ``EngineConfig`` (duck-typed): the connection library plus
    the active translator and separate reviewer selections.  No providers or
    model catalogs are consulted — a suggestion must be a model the user really
    has, not one the app could download.
    """
    candidates: List[Dict[str, str]] = []
    seen = set()

    def add(provider, model, base_url="", label=""):
        provider, model = str(provider or ""), str(model or "")
        if not model:
            return
        key = (provider, model, str(base_url or ""))
        if key in seen:
            return
        seen.add(key)
        candidates.append({"provider": provider, "model": model,
                           "base_url": str(base_url or ""),
                           "label": str(label or provider or model)})

    for connection in getattr(config, "connections", None) or []:
        if not isinstance(connection, dict):
            continue
        provider = str(connection.get("provider") or "")
        base_url = str(connection.get("base_url") or "")
        label = str(connection.get("name") or provider)
        models = [connection.get("model"), *(connection.get("models") or [])]
        for model in dict.fromkeys(str(item or "").strip() for item in models):
            add(provider, model, base_url, label)
    add(getattr(config, "provider", ""), getattr(config, "model", ""),
        getattr(config, "base_url", ""), str(getattr(config, "provider", "") or ""))
    if (getattr(config, "reviewer_mode", "same") == "separate"
            and getattr(config, "reviewer_provider", "")):
        add(getattr(config, "reviewer_provider", ""),
            getattr(config, "reviewer_model", ""),
            getattr(config, "reviewer_base_url", ""),
            str(getattr(config, "reviewer_provider", "") or ""))
    return candidates


def cross_family_suggestion(translator_family: str,
                            candidates: Iterable[Dict[str, Any]],
                            translator=None, reviewer=None) -> Optional[Dict[str, str]]:
    """First configured model from a different, known family (deterministic)."""
    blocked = {
        (str((item or {}).get("provider") or ""),
         str((item or {}).get("model") or ""))
        for item in (translator, reviewer) if isinstance(item, dict)
    }
    options: List[Dict[str, str]] = []
    family = str(translator_family or "").strip().casefold()
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        provider = str(candidate.get("provider") or "")
        model = str(candidate.get("model") or "")
        if not model or (provider, model) in blocked:
            continue
        candidate_family = _candidate_family(candidate)
        if not candidate_family or candidate_family == family:
            continue
        options.append({
            "provider": provider,
            "model": model,
            "base_url": str(candidate.get("base_url") or ""),
            "label": str(candidate.get("label") or provider or model),
            "family": candidate_family,
        })
    if not options:
        return None
    options.sort(key=lambda item: (
        item["label"].casefold(), item["provider"].casefold(),
        item["model"].casefold()))
    return options[0]


def review_family_hint(translator, reviewer, candidates=(),
                       *, reviewer_inherited: bool = False) -> Dict[str, Any]:
    """The complete hint payload for settings and preparation pages.

    ``show`` is true only when both families are known and equal.  ``suggestion``
    is a configured cross-family model or ``None`` (the UI then explains why it
    cannot suggest one).  Nothing here is enforced.
    """
    left, right = _target(translator), _target(reviewer)
    left_family = model_family(**left)
    right_family = model_family(**right)
    payload: Dict[str, Any] = {
        "show": False,
        "family": "",
        "translator_family": left_family,
        "reviewer_family": right_family,
        "reviewer_inherited": bool(reviewer_inherited),
        "suggestion": None,
    }
    if not left_family or not right_family or left_family != right_family:
        return payload
    suggestion = cross_family_suggestion(left_family, candidates,
                                         translator=left, reviewer=right)
    payload.update({
        "show": True,
        "family": left_family,
        "family_label": family_label(left_family),
        "suggestion": suggestion,
    })
    return payload


def hint_for_config(config, candidates=None) -> Dict[str, Any]:
    """Hint payload from an ``EngineConfig``-like object (preparation page)."""
    translator = {
        "provider": str(getattr(config, "provider", "") or ""),
        "model": str(getattr(config, "model", "") or ""),
        "base_url": str(getattr(config, "base_url", "") or ""),
    }
    separate = (str(getattr(config, "reviewer_mode", "same") or "same") == "separate"
                and str(getattr(config, "reviewer_provider", "") or "")
                and str(getattr(config, "reviewer_model", "") or ""))
    if separate:
        reviewer = {
            "provider": str(getattr(config, "reviewer_provider", "") or ""),
            "model": str(getattr(config, "reviewer_model", "") or ""),
            "base_url": str(getattr(config, "reviewer_base_url", "") or ""),
        }
    else:
        reviewer = translator
    return review_family_hint(
        translator, reviewer,
        configured_candidates(config) if candidates is None else candidates,
        reviewer_inherited=not separate)


__all__ = [
    "FAMILY_LABELS",
    "FAMILY_RULES",
    "configured_candidates",
    "cross_family_suggestion",
    "family_label",
    "hint_for_config",
    "model_family",
    "review_family_hint",
    "same_family",
]
