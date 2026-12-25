"""Qt 客户端的界面语言（桌面端 i18n）。

约定照搬 Web 端那份目录：**中文原文就是键**（`{"理论框架": "Theoretical framework"}`）。
这样两端可以共享同一批文案，而 Qt 端特有的措辞单独放在 `qt-<code>.json`。

查找顺序（永不抛异常，也永不显示空字符串）：

1. Qt 目录 `folith/resources/locales/qt-<code>.json`（桌面端自己的文案）；
2. Web 目录 `folith/resources/locales/<code>.json`（两边一字不差的那部分，直接复用）；
3. 中文原文本身。

设计取舍：

* 不做 `.ts`/`lupdate` 那一套：仓库已经有 1500 条文案的 JSON 目录，另起一套只会分叉；
* 语言在**启动时**确定（`FOLITH_UI_LANGUAGE` 环境变量优先，其次是设置里保存的值）；
  切换语言需要重建窗口，所以设置页明确写「重启后生效」，不假装能热切换；
* 缺条目**不是错误**：回退到中文原文，由 `scripts/qt_i18n_coverage.py` 如实报告覆盖率。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from itertools import chain
from pathlib import Path

#: (代码, 下拉框里显示的名称)。简体中文是基准语言，也是回退语言。
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("zh-CN", "简体中文"),
    ("en", "English (experimental)"),
    ("es", "Español (experimental)"),
    ("ru", "Русский (experimental)"),
    ("ar", "العربية (experimental)"),
    ("fr", "Français (experimental)"),
    ("de", "Deutsch (experimental)"),
)

#: 需要从右到左排版的语种。
RTL_LANGUAGES = frozenset({"ar", "he", "fa", "ur"})

ENV_VAR = "FOLITH_UI_LANGUAGE"
DEFAULT_LANGUAGE = "zh-CN"

LOCALES_DIR = Path(__file__).resolve().parent / "resources" / "locales"

_state: dict[str, str] = {"code": DEFAULT_LANGUAGE}


def available_languages() -> tuple[tuple[str, str], ...]:
    return LANGUAGES


def language_label(code: str) -> str:
    return dict(LANGUAGES).get(code, code)


def normalize(code: str | None) -> str:
    """未知/空值回退到基准语言，避免因为一个拼错的环境变量把界面变成原文。"""
    value = str(code or "").strip()
    for known, _label in LANGUAGES:
        if value.lower() == known.lower():
            return known
    return DEFAULT_LANGUAGE


def language() -> str:
    return _state["code"]


def set_language(code: str | None) -> str:
    _state["code"] = normalize(code)
    return _state["code"]


def is_rtl(code: str | None = None) -> bool:
    return normalize(code or _state["code"]) in RTL_LANGUAGES


def list_separator() -> str:
    """Join short inline lists (cues, names) with the interface language's mark."""
    code = _state["code"]
    if code == "zh-CN":
        return "、"
    if code == "ar":
        return "، "
    return ", "


def pair_separator() -> str:
    """Separate a compact target and its short reason in one visual cell."""
    code = _state["code"]
    if code == "zh-CN":
        return "　"
    if code == "ar":
        return "، "
    return " — "


@lru_cache(maxsize=32)
def _catalog(kind: str, code: str) -> dict[str, str]:
    path = LOCALES_DIR / f"{kind}-{code}.json" if kind == "qt" else \
        LOCALES_DIR / f"{code}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def catalog_path(kind: str, code: str) -> Path:
    return (LOCALES_DIR / f"qt-{code}.json" if kind == "qt"
            else LOCALES_DIR / f"{code}.json")


def has_entry(code: str, text: str) -> bool:
    return text in _catalog("qt", code) or text in _catalog("web", code)


_TEMPLATE_RE_CACHE: dict[str, re.Pattern[str]] = {}


def _template_pattern(template: str):
    """把 `已冻结交付 v{v0}` 这样的模板编译成一条可匹配实际标签的正则。

    为什么需要它：状态标签由**核心**拼出来（`已冻结交付 v3`），Qt 端只在显示时
    才拿到整串；如果只做精确匹配，这类"带数字的状态"永远翻译不了。这里把模板的
    字面部分转义、占位符变成捕获组，就能在不改核心的前提下翻译整串。
    """
    import re as _re

    cached = _TEMPLATE_RE_CACHE.get(template)
    if cached is not None:
        return cached
    parts = _re.split(r"(\{v\d\})", template)
    pattern = ""
    names: list[str] = []
    for part in parts:
        match = _re.fullmatch(r"\{(v\d)\}", part)
        if match:
            names.append(match.group(1))
            pattern += "(.+?)"
        else:
            pattern += _re.escape(part)
    compiled = _re.compile("^" + pattern + "$")
    _TEMPLATE_RE_CACHE[template] = compiled
    return compiled


# 只有这些运行时模板的 v0 是另一个受控用途标签；段号、单元 id 和
# 其他模板中的文件名/正文/用户输入保持原值。
_RUNTIME_PURPOSE_TEMPLATES = frozenset({
    "已向模型发送请求（{v0}）",
    "已收到模型响应（{v0}）",
    "已收到模型响应（{v0}），仍有 {v1} 个请求进行中",
    "等待模型响应：{v0}（{v1} 个请求进行中）",
})


_RUNTIME_PURPOSE_LABEL_TEMPLATES = (
    "正在翻译第 {v0}–{v1} 段",
    "原文清理批次 #{v0}",
    "自动标注批次 #{v0}",
    "全文语义理解（{v0}）",
)


_PLACEHOLDER_ORDER_CACHE: dict = {}


def _sorted_placeholder_templates(code: str, catalog: dict) -> tuple:
    """Cached, most-specific-first order of the catalog's placeholder templates."""
    cached = _PLACEHOLDER_ORDER_CACHE.get(code)
    if cached is None:
        import re as _re
        # "{v0}，{v1}" or "《{v0}》" say nothing by themselves: they would match any
        # sentence with that punctuation and rewrite text a model or user wrote.
        templates = [key for key in catalog if "{v" in key
                     and _re.search(r"[^\W_]", _re.sub(r"\{v\d\}", "", key))]
        cached = tuple(sorted(templates,
                              key=lambda key: len(_re.sub(r"\{v\d\}", "", key)),
                              reverse=True))
        _PLACEHOLDER_ORDER_CACHE[code] = cached
    # A per-language cache can outlive a test's or a plugin's catalog swap.
    # Never KeyError on a template the current catalog does not contain.
    return ((key, catalog[key]) for key in cached if key in catalog)


@lru_cache(maxsize=1)
def _chinese_wordings() -> tuple[dict[str, str], tuple[tuple[str, str], ...]]:
    """中文界面上换了说法的核心交付状态：（整句，带占位符的模板）。

    只认「冻结交付」这一族：目录里别的条目即使值和键不同，也照旧按核心原文显示。
    """
    changed = {key: value for key, value in _catalog("qt", DEFAULT_LANGUAGE).items()
               if key != value and "冻结交付" in key}
    return ({key: value for key, value in changed.items() if "{v" not in key},
            tuple((key, value) for key, value in changed.items() if "{v" in key))


def _chinese_wording(text: str) -> str:
    """核心的状态值在代码里要逐字比对，不能改；中文界面想换一种说法，就写在中文目录里。"""
    import re as _re

    exact, templates = _chinese_wordings()
    if text in exact:
        return exact[text]
    for template, wording in templates:
        match = _template_pattern(template).match(text)
        if match:
            names = _re.findall(r"\{(v\d)\}", template)
            return wording.format(**dict(zip(names, match.groups())))
    return text


def tr_dynamic(value: str) -> str:
    """翻译**运行时**才出现的标签（核心产出的状态、语言名、段落状态）。

    先精确查目录；查不到再用带 `{v0}` 的模板去匹配（例如 `已冻结交付 v3`）；
    仍然不匹配就原样返回——宁可显示中文，也不能显示空白或半截。
    """
    text = str(value)
    code = _state["code"]
    if not text:
        return text
    if code == DEFAULT_LANGUAGE:
        return _chinese_wording(text)
    direct = (_catalog("qt", code).get(text) or _catalog("web", code).get(text))
    if direct:
        return direct
    import re as _re

    catalog = _catalog("qt", code)
    # 用途模板先于“{v0} 段”等宽泛模板匹配，防止只翻译到句尾。
    runtime_templates = (*_RUNTIME_PURPOSE_TEMPLATES, *_RUNTIME_PURPOSE_LABEL_TEMPLATES)
    # P15/A-80: only placeholder templates can match; compute their
    # most-specific-first order once per language catalog and reuse it.
    fallback = _sorted_placeholder_templates(code, catalog)
    candidates = chain(((template, catalog[template]) for template in runtime_templates
                        if template in catalog), fallback)
    for template, translated in candidates:
        if "{v" not in template:
            continue
        match = _template_pattern(template).match(text)
        if not match:
            continue
        names = _re.findall(r"\{(v\d)\}", template)
        try:
            values = dict(zip(names, match.groups()))
            if template in _RUNTIME_PURPOSE_TEMPLATES:
                values["v0"] = tr_dynamic(values["v0"])
            return translated.format(**values)
        except (KeyError, IndexError, ValueError):
            continue
    return text


def tr(text: str, **fmt) -> str:
    """把中文原文翻成当前语言；`fmt` 用于 `{name}` 占位符。"""
    source = str(text)
    code = _state["code"]
    if code == DEFAULT_LANGUAGE:
        translated = source
    else:
        translated = (_catalog("qt", code).get(source)
                      or _catalog("web", code).get(source)
                      or source)
    if not fmt:
        return translated
    try:
        return translated.format(**fmt)
    except (KeyError, IndexError, ValueError):
        # 翻译里占位符写坏了不能让界面炸掉：退回原文并保持可读。
        try:
            return source.format(**fmt)
        except (KeyError, IndexError, ValueError):
            return source


def tr_n(text: str, count: int, **fmt) -> str:
    """Like :func:`tr`, but picks the singular form when ``count == 1``.

    A catalog may carry ``"<原文>#one"`` for languages that change the noun
    ("1 task", "1 tarea"); languages without it fall back to the normal entry.
    """
    if int(count) == 1 and _state["code"] != DEFAULT_LANGUAGE:
        singular = _catalog("qt", _state["code"]).get(f"{text}#one")
        if singular:
            try:
                return singular.format(**fmt) if fmt else singular
            except (KeyError, IndexError, ValueError):
                pass
    return tr(text, **fmt)
