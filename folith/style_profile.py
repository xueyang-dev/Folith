"""预定义 Style Profiles + Quick Profiling 结构化推荐。

设计约束（Folith 工程原则）：
- LLM 不做"自由发明风格"，只在预定义 profile 集合中选择，并允许少量参数微调；
- 推荐结果必须是结构化 JSON，归一化后成为可版本化 artifact（style_profile_id）；
- 失败时确定性降级（general + 0 置信度 + warning），绝不静默伪造推荐；
- 采样复用 document_profile.distributed_sample 的首/中/尾分布式策略，
  普通文档只需 3000-6000 字符即可判断文体。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import models
from .document_profile import distributed_sample

# ---------------- 预定义 Style Profiles ----------------

STYLE_PROFILES: Dict[str, Dict[str, Any]] = {
    "academic": {
        "name": "学术书面语",
        "summary": "正式 · 客观 · 术语保守 · 保留引文",
        "params": {
            "register": "formal",
            "terminology": "conservative",
            "citation_preservation": "strict",
            "sentence_strategy": "moderate_explication",
            "proper_names": "preserve_original_on_first_occurrence",
            "rhetoric": "restrained",
            "target_density": "medium-high",
        },
        "rules": [
            "保持正式、克制、客观的表达风格",
            "术语遵循术语库并保持全文一致，专有名词首次出现时保留原文",
            "严格保留引文、引用标注、作者名与机构名",
            "适度显化复杂句的逻辑关系，句式遵循目标语言规范",
        ],
    },
    "technical": {
        "name": "专业技术",
        "summary": "准确 · 简洁 · 术语一致 · 保留代码与符号",
        "params": {
            "register": "neutral",
            "terminology": "strict",
            "citation_preservation": "normal",
            "sentence_strategy": "split_long",
            "proper_names": "preserve_original",
            "rhetoric": "plain",
            "target_density": "high",
        },
        "rules": [
            "术语严格遵循术语库并保持全文一致",
            "句式简洁，优先保证步骤与逻辑清晰",
            "数字、单位、代码、命令与路径保持原样",
        ],
    },
    "professional": {
        "name": "通用专业",
        "summary": "规范 · 中性 · 清晰",
        "params": {
            "register": "semi_formal",
            "terminology": "balanced",
            "citation_preservation": "normal",
            "sentence_strategy": "moderate_restructure",
            "proper_names": "common_usage",
            "rhetoric": "neutral",
            "target_density": "medium",
        },
        "rules": [
            "表达规范、中性、清晰，避免口语化",
            "术语优先遵循术语库，专有名词采用通行译法",
            "保留数字、日期、引用标注与 URL",
        ],
    },
    "literary": {
        "name": "文学表达",
        "summary": "保留语气与意象 · 译文自然",
        "params": {
            "register": "artistic",
            "terminology": "creative",
            "citation_preservation": "light",
            "sentence_strategy": "recreate_rhythm",
            "proper_names": "common_usage",
            "rhetoric": "expressive",
            "target_density": "low-medium",
        },
        "rules": [
            "保留原文叙事语气、人物口吻与意象",
            "对话保持自然，不做不必要的书面化处理",
            "人名与地名优先采用通行译法",
        ],
    },
    "legal": {
        "name": "法律文书",
        "summary": "严谨 · 术语锁定 · 保留条款结构",
        "params": {
            "register": "formal",
            "terminology": "locked",
            "citation_preservation": "strict",
            "sentence_strategy": "preserve_structure",
            "proper_names": "preserve_original",
            "rhetoric": "precise",
            "target_density": "high",
        },
        "rules": [
            "术语严格遵循术语库，法条与条款编号保持原样",
            "句式严谨，保留原文条款结构与逻辑连接",
            "引用的法律文本、判例编号与日期不得改写",
        ],
    },
    "publicity": {
        "name": "宣传推广",
        "summary": "流畅 · 有感染力 · 适度本地化",
        "params": {
            "register": "persuasive",
            "terminology": "light",
            "citation_preservation": "light",
            "sentence_strategy": "free_restructure",
            "proper_names": "localized",
            "rhetoric": "engaging",
            "target_density": "low",
        },
        "rules": [
            "译文流畅自然，保持原文的感染力与号召力",
            "可适度本地化表达，让目标读者产生共鸣",
            "品牌名、产品名与专有名词保留官方译法",
        ],
    },
    "general": {
        "name": "通用",
        "summary": "自然通顺 · 中性",
        "params": {
            "register": "neutral",
            "terminology": "balanced",
            "citation_preservation": "normal",
            "sentence_strategy": "moderate_restructure",
            "proper_names": "common_usage",
            "rhetoric": "neutral",
            "target_density": "medium",
        },
        "rules": [
            "译文自然通顺，符合目标语言表达习惯",
            # 与译者系统提示（#648 的 genre-neutral 基线）对齐：专名按术语表/既定
            # 译法走，不再要求「保留原文」——那是与系统提示互相打架的一条规则。
            "专有名词采用通行译法并与术语表、前文译法一致；"
            "数字、引用标注与 URL 保留原样",
        ],
    },
}

STYLE_IDS: List[str] = list(STYLE_PROFILES)


def style_profile_id(profile: Dict[str, Any]) -> str:
    """稳定 ID：规范化 JSON 的 sha256 前 12 位，供版本化引用。"""
    canonical = json.dumps(profile, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


_RECOMMENDED_RULES_LIMIT = 6

#: 文学风格英译中规则：仅在文学风格、目标语言为简体中文、源语言为英文时启用。
LITERARY_ZH_HEADING = "译入中文时的补充规则："
LITERARY_ZH_RULES: Tuple[str, ...] = (
    "1. 长定语、从句层层叠加时，先抓主干，再按中文语序拆成分句；条件、否定、范围不得丢。原作刻意写长的句子保留节奏。",
    "2. 被动句和抽象名词作主语的句子，优先写成「谁做了什么」；原文没说是谁做的，不要补。",
    "3. 代词所指不清时改用原词；多义词按上下文定义，不取最常见义。",
    "4. 习语和比喻先弄清意思；形象在中文里说得通就保留，说不通就换成意思相当的说法，不加解释。",
    "5. 有意的重复、反讽、粗俗和口语保留原有力度，不拔高，不改成书面语。",
)
LITERARY_ZH_BLOCK = LITERARY_ZH_HEADING + "\n" + "\n".join(LITERARY_ZH_RULES)


def literary_zh_rules_active(target_lang: str, source_lang: str) -> bool:
    """True when the 5 literary English-to-Simplified-Chinese rules apply."""
    from .engine.glossary_checks import is_simplified_chinese_target
    from .textual import is_english_language
    return bool(str(target_lang or "").strip() and str(source_lang or "").strip()
                and is_simplified_chinese_target(target_lang)
                and is_english_language(source_lang))


def style_direction(state: Any, *, started: bool = False) -> Tuple[str, str]:
    """Resolve the task direction for style rules, recording a detected source."""
    from . import source_languages

    source_languages.ensure_state_language(state)
    if started or not isinstance(state, dict):
        return "", ""
    return str(state.get("target_lang") or ""), str(state.get("source_lang") or "")


def apply_literary_zh_rules(style_rules: str, *, target_lang: str = "",
                             source_lang: str = "") -> str:
    """Append the 5 rules after literary base rules; user rules stay last."""
    text = str(style_rules or "")
    if LITERARY_ZH_BLOCK in text or not literary_zh_rules_active(target_lang, source_lang):
        return text
    base = "；".join(STYLE_PROFILES["literary"]["rules"])
    stripped = text.strip()
    if not stripped.startswith(base):
        return text
    tail = stripped[len(base):].strip()
    if tail.startswith(("。", "；")):
        tail = tail[1:].strip()
    result = base + "。\n\n" + LITERARY_ZH_BLOCK
    return result + ("\n" + tail if tail else "")


def split_literary_zh_block(style_rules: str) -> Tuple[str, str]:
    """Separate the 5-rule block from surrounding style rules for prompt order."""
    text = str(style_rules or "")
    if LITERARY_ZH_BLOCK not in text:
        return text.strip(), ""
    before, after = text.split(LITERARY_ZH_BLOCK, 1)
    block = LITERARY_ZH_BLOCK
    tail = after.strip()
    if tail:
        block += "\n" + tail
    return before.strip(), block


def merge_user_style_rules(style_rules: str, user_rules: str) -> str:
    """Put user/project rules after the 5-rule block; keep legacy order otherwise."""
    from .learned_style.prompt import split
    extra, learned = split(user_rules)
    text, earlier = split(style_rules)
    extra, learned = extra.strip(), learned or earlier
    stripped = text.strip()
    if not extra:
        merged = stripped if learned else text
    elif LITERARY_ZH_BLOCK in stripped:
        merged = stripped + "\n" + extra
    else:
        merged = "；".join(part for part in (extra, stripped) if part)
    # 译者文风优先级最低，又要压过通用文体要求，所以总放在最后。
    return "\n".join(part for part in (merged, learned) if part)


def _recommended_rule_texts(value: Any) -> List[str]:
    """把 ``recommended_rules`` 里的自然语言规则取出来（没有就不编）。

    LLM 的风格推荐把 ``recommended_rules`` 写成对象（见 ``_style_system_prompt``），
    历史实现整个人丢掉。这里只接受**能直接当规则用**的文字：

    * ``["更书面一些", ...]`` 或 ``{"rules": [...]}``：逐条取用；
    * ``{"register": "formal"}`` 这类结构化参数不是规则句子，跳过——把它们拼成
      ``register=formal`` 塞进中文提示只会污染风格规则（界面另有一套特征等级）。

    单条超过 200 字、空串、非字符串都不会进规则文本。
    """
    if isinstance(value, str):
        candidates: List[Any] = [value]
    elif isinstance(value, (list, tuple)):
        candidates = list(value)
    elif isinstance(value, dict):
        nested = value.get("rules")
        if isinstance(nested, str):
            candidates = [nested]
        elif isinstance(nested, (list, tuple)):
            candidates = list(nested)
        else:
            candidates = []
    else:
        return []
    texts: List[str] = []
    seen = set()
    for item in candidates:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or len(text) > 200:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        texts.append(text)
        if len(texts) >= _RECOMMENDED_RULES_LIMIT:
            break
    return texts


def profile_to_rules(profile: Dict[str, Any], *, target_lang: str = "",
                     source_lang: str = "") -> str:
    """把选中的 Style Profile（含微调参数与推荐规则）转成管线用的规则文本。"""
    profile = profile or {}
    base_id = profile.get("selected") or profile.get("recommended_style") or "general"
    target_lang = str(target_lang or profile.get("target_lang") or "")
    source_lang = str(source_lang or profile.get("source_lang") or "")
    base_rules = list(STYLE_PROFILES.get(base_id, STYLE_PROFILES["general"])["rules"])
    # 智能画像给出的规则优先于模板里的同类说明：放在基础规则之后，模型按顺序读，
    # 后面的具体补充覆盖前面的泛化说法。
    extras = _recommended_rule_texts(profile.get("recommended_rules"))
    adjustments = profile.get("adjustments") or {}
    for key, label in (("formality", "表达正式度"),
                       ("terminology", "术语保守程度"),
                       ("restructuring", "句法重构幅度"),
                       ("form_preservation", "原文形式保留")):
        value = adjustments.get(key)
        if isinstance(value, (int, float)):
            extras.append(f"{label}：{int(value)}/100")
    if base_id == "literary" and literary_zh_rules_active(target_lang, source_lang):
        parts = ["；".join(base_rules) + "。", LITERARY_ZH_BLOCK]
        if extras:
            parts.append("；".join(extras) + "。")
        return "\n\n".join(parts)
    rules = [*base_rules, *extras]
    return "；".join(rules) + "。" if rules else "保持原文风格。"


# ---------------- 文学作品沿用产品默认风格时的自动切换 ----------------

#: 文本类型里出现这些词，说明是虚构/文学创作，不是“关于文学的学术文本”。
_FICTION_GENRE_MARKERS = (
    "小说", "诗", "散文", "戏剧", "剧本", "童话", "故事", "回忆录",
    "fiction", "novel", "poem", "poetry", "short story", "memoir", "drama",
)
_NONFICTION_GENRE_MARKERS = (
    "学术", "论文", "专著", "教材", "研究", "评论", "综述",
    "理论", "写作", "报道", "新闻",
    "academic", "thesis", "paper", "monograph", "textbook", "review",
    # "novel studies" / "fiction writing" / "drama criticism" are nonfiction
    # *about* literature, not fiction themselves (#849).
    "studies", "criticism", "theory", "writing", "reportage", "journalism", "news",
)

#: 任务状态里记录自动切换的键：{"from": 原规则, "to": 文学规则}。
AUTO_STYLE_STATE_KEY = "style_rules_auto_literary"


def is_fiction_profile(document_profile: Any) -> bool:
    """文档画像是否指向文学创作（长篇小说、诗歌等）。

    以 genre 为准：domain「文学」也可能是文学理论专著。genre 为空时，只有
    domain 恰好是「文学」才算。
    """
    if not isinstance(document_profile, dict):
        return False
    genre = str(document_profile.get("genre") or "").strip().casefold()
    domain = str(document_profile.get("domain") or "").strip().casefold()
    if genre:
        if any(marker in genre for marker in _NONFICTION_GENRE_MARKERS):
            return False
        return any(marker in genre for marker in _FICTION_GENRE_MARKERS)
    return domain in {"文学", "literature", "fiction"}


_TECHNICAL_GENRE_MARKERS = (
    "技术", "手册", "文档", "指南", "教程", "规范", "api", "白皮书",
    "technical", "manual", "documentation", "guide", "specification", "tutorial",
)
_LEGAL_GENRE_MARKERS = (
    "法律", "合同", "协议", "条例", "法规", "判例", "诉讼",
    "legal", "contract", "agreement", "statute", "regulation", "law",
)
_PUBLICITY_GENRE_MARKERS = (
    "宣传", "营销", "广告", "推广", "公关", "新闻稿", "品牌故事",
    "marketing", "publicity", "advertising", "promotional", "press release",
)


def infer_style_profile_id(document_profile: Any) -> Optional[str]:
    """Map a document profile to a predefined STYLE_PROFILES id, or None."""
    if not isinstance(document_profile, dict):
        return None
    if is_fiction_profile(document_profile):
        return "literary"
    genre = str(document_profile.get("genre") or "").strip().casefold()
    domain = str(document_profile.get("domain") or "").strip().casefold()
    combined = f"{genre} {domain}".strip()
    if not combined:
        return None
    if any(m in combined for m in _LEGAL_GENRE_MARKERS):
        return "legal"
    if any(m in genre for m in _NONFICTION_GENRE_MARKERS):
        return "academic"
    if any(m in combined for m in _TECHNICAL_GENRE_MARKERS):
        return "technical"
    if any(m in combined for m in _PUBLICITY_GENRE_MARKERS):
        return "publicity"
    return None


def genre_rules_replacing_default(
    style_rules: str,
    default_rules: str,
    document_profile: Any,
    *,
    legacy_defaults: tuple[str, ...] = (),
    target_lang: str = "",
    source_lang: str = "",
) -> Optional[Tuple[str, str]]:
    """Replace an untouched product default with the detected genre's style rules.

    Returns ``(profile_id, new_rules)`` when switched, or ``None`` if the user
    supplied custom rules or no concrete genre matched.
    """
    # Only a field that is *exactly* an untouched default may be adapted: a stored
    # value that merely contains the default plus the user's own rule is custom
    # and stays verbatim (CX-49).
    rules = str(style_rules or "").strip()
    candidates = [str(d).strip() for d in (default_rules, *legacy_defaults) if str(d or "")]
    if rules not in candidates:
        return None
    profile_id = infer_style_profile_id(document_profile)
    if not profile_id or profile_id not in STYLE_PROFILES:
        return None
    return profile_id, profile_to_rules(
        {"selected": profile_id}, target_lang=target_lang, source_lang=source_lang)


def literary_rules_replacing_default(style_rules: str, default_rules: str,
                                     document_profile: Any, *,
                                     target_lang: str = "",
                                     source_lang: str = "") -> Optional[str]:
    """把未经修改的产品默认风格（学术书面语、专名保留原文）换成文学风格。

    只有规则里仍含完整的默认文本时才替换；用户或项目写过的规则原样保留。
    返回 ``None`` 表示不切换。
    """
    rules = str(style_rules or "").strip()
    default_rules = str(default_rules or "").strip()
    # Exact match only: a stored value that contains the default plus the user's
    # own rules is custom and must not be rewritten (CX-49).
    if not default_rules or rules != default_rules:
        return None
    if not is_fiction_profile(document_profile):
        return None
    return profile_to_rules(
        {"selected": "literary"}, target_lang=target_lang, source_lang=source_lang)


# ---------------- 结构化推荐 ----------------

def _parse_json_object(text: Any) -> Optional[Dict[str, Any]]:
    """宽容解析 JSON 对象：剥离 Markdown 代码块与前后解释文字。"""
    if not isinstance(text, str) or not text.strip():
        return None
    candidate = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.DOTALL)
    candidate = re.sub(r"\s*```$", "", candidate, flags=re.DOTALL).strip()
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", candidate):
        try:
            obj, _ = decoder.raw_decode(candidate[m.start():])
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _source_language_values() -> list:
    from folith.source_languages import SOURCE_LANGUAGES

    return [value for value, _english, _code in SOURCE_LANGUAGES]


def _style_prompt(target_lang: str = "") -> str:
    lang_hint = f"（目标语言：{target_lang}）" if target_lang else ""
    profile_lines = "\n".join(
        f"- {pid}（{meta['name']}）：{meta['summary']}"
        for pid, meta in STYLE_PROFILES.items())
    return (
        "你是一位严谨的文本分析专家。请基于用户提供的文档样本做【快速画像与风格推荐】"
        f"{lang_hint}，输出单一合法 JSON 对象，不要包含任何解释文字。\n"
        "可选风格（只允许从中选择，不得自创风格）：\n"
        f"{profile_lines}\n"
        "JSON 结构：\n"
        '{\n'
        ' "document_profile": {\n'
        '   "domain": "学科领域，如 语言学/历史学/计算机科学",\n'
        '   "subdomain": "细分领域",\n'
        '   "genre": "文本类型，如 学术专著/教材/访谈/营销文案",\n'
        '   "audience": "目标读者",\n'
        '   "register": "语域，如 正式书面语/半正式/口语化",\n'
        '   "style_constraints": "文体与风格约束（翻译时要遵守的要点）",\n'
        '   "confidence": 0.0-1.0,\n'
        '   "sections": []\n'
        ' },\n'
        ' "source_language": "样本的原文语言，只能是以下之一：' + "、".join(_source_language_values()) + '；混合时写主要语言，无法判断留空",\n'
        ' "style_recommendation": {\n'
        '   "document_type": "文档类型细分，如 academic_monograph",\n'
        '   "domain": ["领域标签数组"],\n'
        '   "register": "语域标签",\n'
        '   "target_audience": "目标读者",\n'
        '   "recommended_style": "必须是上述可选风格之一",\n'
        '   "confidence": 0.0-1.0,\n'
        '   "reasons": ["2-4 条中文依据，如：理论术语密集；学术引用频繁；长句比例较高；面向专业读者"],\n'
        '   "recommended_rules": {}\n'
        ' }\n'
        '}\n'
        "要求：\n"
        "1. 只依据样本中的真实文本，不要臆造；不确定的字段留空。\n"
        "2. recommended_style 必须在给定列表内，这是硬约束。\n"
        "3. reasons 使用中文，简明具体。"
    )


def _normalize_style_recommendation(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return _fallback_recommendation()
    recommended = raw.get("recommended_style")
    if recommended not in STYLE_PROFILES:
        recommended = "general"
    reasons = raw.get("reasons")
    if not isinstance(reasons, list):
        reasons = []
    reasons = [str(r).strip() for r in reasons if str(r).strip()][:4]
    domains = raw.get("domain")
    if not isinstance(domains, list):
        domains = []
    domains = [str(d).strip() for d in domains if str(d).strip()][:6]
    try:
        confidence = float(raw.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    rules = raw.get("recommended_rules")
    if not isinstance(rules, dict):
        rules = {}
    return {
        "document_type": str(raw.get("document_type") or ""),
        "domain": domains,
        "register": str(raw.get("register") or ""),
        "target_audience": str(raw.get("target_audience") or ""),
        "recommended_style": recommended,
        "confidence": confidence,
        "reasons": reasons,
        "recommended_rules": rules,
    }


def _fallback_recommendation() -> Dict[str, Any]:
    return {
        "document_type": "",
        "domain": [],
        "register": "",
        "target_audience": "",
        "recommended_style": "general",
        "confidence": 0.0,
        "reasons": ["无法完成自动画像（未配置 AI 引擎或模型调用失败），请手动选择风格"],
        "recommended_rules": {},
    }


def quick_profile(
    paragraphs: List[str],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str = "",
    base_url: Optional[str] = None,
    call_llm: Optional[Callable] = None,
) -> Tuple[models.DocumentProfile, Dict[str, Any], List[str]]:
    """快速画像 + 风格推荐。

    返回 (document_profile, style_recommendation, warnings)。
    一次 LLM 调用同时产出文档画像与风格推荐；任何失败都走确定性降级，
    绝不返回伪造的成功结果。
    """
    warnings: List[str] = []
    samples = distributed_sample(paragraphs)
    if not samples:
        warnings.append("快速画像失败：无可用的文本样本")
        return models.default_document_profile(), _fallback_recommendation(), warnings

    sample_text = "\n\n".join(
        f"【样本 {w['window'] + 1}，段落 {w['start_segment']}-{w['end_segment']}】\n{w['text']}"
        for w in samples)
    if call_llm is None:
        import core
        call_llm = core.call_llm

    last_err = "模型未返回内容"
    for _attempt in range(3):
        try:
            call_kwargs = {"temperature": 0.1}
            if base_url is not None:
                call_kwargs["base_url"] = base_url
            res = call_llm(provider, api_key, model, _style_prompt(target_lang),
                           sample_text, **call_kwargs)
            raw = _parse_json_object(res)
            if raw is None:
                raise ValueError("返回内容不是合法 JSON 对象")
            doc_raw = raw.get("document_profile")
            style_raw = raw.get("style_recommendation")
            if not isinstance(style_raw, dict):
                raise ValueError("缺少 style_recommendation 字段")
            doc_profile = models.normalize_document_profile(doc_raw)
            style_rec = _normalize_style_recommendation(style_raw)
            # 同一次调用顺带判断原文语言；对不上目录的写法一律留空（不猜）。
            from folith.source_languages import match as _match_language

            style_rec["source_language"] = _match_language(raw.get("source_language"))
            return doc_profile, style_rec, warnings
        except Exception as exc:  # noqa: BLE001 - LLM 输出不可控，统一降级
            # Provider failures are surfaced as actionable product copy.  Keep
            # malformed-model-output diagnostics for local/custom callables,
            # but never expose a relay's raw error body (which may contain
            # credentials or an opaque HTTP-only message).
            try:
                import core
                provider_status = core.provider_error_status(exc)
                last_err = (provider_status["message"]
                            if provider_status["status"] != "unknown"
                            else str(exc))
            except Exception:  # pragma: no cover - defensive import fallback
                last_err = str(exc)
    warnings.append(f"快速画像失败（{last_err}），已降级为通用风格")
    return models.default_document_profile(), _fallback_recommendation(), warnings
