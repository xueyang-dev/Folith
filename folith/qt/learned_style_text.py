"""学到的文风：界面上的数字、类型和说明怎么写。不含控件。"""
from __future__ import annotations

import html

from folith.learned_style import measures

from . import button_style, i18n, style as style_module, theme as theme_module

GENRES = ((measures.FICTION, "小说"), (measures.ACADEMIC, "论文"), (measures.GENERAL, "文章"))
#: 例句只截取命中处前后这么多字，长段落不整段摆出来。
AROUND = 46


def genre_label(genre: str) -> str:
    return i18n.tr_dynamic(dict(GENRES).get(genre, "文章"))


def by_character(language: str) -> bool:
    return measures.family(language) in ("zh", "ja")


def amount(units: int, language: str) -> str:
    """资料长度：中文、日文按字，其他按词。"""
    chars = by_character(language)
    if i18n.language() == i18n.DEFAULT_LANGUAGE and units >= 10000:
        size = f"{units / 10000:.1f}".removesuffix(".0")
        return i18n.tr('{v0} 万字', v0=size) if chars else i18n.tr('{v0} 万词', v0=size)
    size = f"{units:,}"
    return i18n.tr('{v0} 字', v0=size) if chars else i18n.tr('{v0} 词', v0=size)


def _number(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}".removesuffix(".0")


def value_text(trait: dict, language: str) -> str:
    """列表右侧的数字：88%、平均 17 字、每千字 0.6 次。"""
    kind, value = trait["kind"], trait["value"]
    if kind == "rate" and not trait["hits"]:
        return i18n.tr('没有出现')
    if kind == "ratio":
        return f"{value * 100:.0f}%"
    if kind == "mean":
        text = f"{value:.0f}"
        return i18n.tr('平均 {v0} 字', v0=text) if by_character(language) else i18n.tr('平均 {v0} 词', v0=text)
    text = _number(value)
    return i18n.tr('每千字 {v0} 次', v0=text) if by_character(language) else i18n.tr('每千词 {v0} 次', v0=text)


def basis_text(trait: dict, language: str) -> str:
    """数字旁边的分母。"""
    if trait["kind"] == "ratio":
        return i18n.tr('{v0} 处中有 {v1} 处', v0=f"{trait['total']:,}", v1=f"{trait['hits']:,}")
    if trait["kind"] == "mean":
        return i18n.tr('共 {v0} 句', v0=f"{trait['total']:,}")
    return i18n.tr('{v0}中有 {v1} 次', v0=amount(trait["total"], language), v1=f"{trait['hits']:,}")


def source_text(trait: dict, part: dict, language: str) -> str:
    if trait["kind"] == "ratio":
        return i18n.tr('{v0} / {v1} 处', v0=f"{part['hits']:,}", v1=f"{part['total']:,}")
    return value_text({**trait, "value": part["value"], "hits": part["hits"]}, language)


def serif(body: str, size: int) -> str:
    """例句用衬线体。写进富文本：控件上的字体会被全局样式表盖掉。"""
    families = ",".join(f"'{name}'" for name in theme_module.SERIF_STACK)
    return f'<span style="font-family:{families}; font-size:{size}px">{body}</span>'


def mark(body: str) -> str:
    """命中的词：在卡片底色上掺一点警示色，日间夜间都看得见。"""
    tokens = theme_module.tokens(style_module.current_theme())
    colour = button_style.mix(theme_module.qcolor(style_module.html_color("bg-surface")),
                              theme_module.qcolor(tokens["warning"]), 0.18).name()
    return f'<span style="background-color:{colour}">{body}</span>'


def excerpt(text: str, start: int, end: int) -> str:
    """命中处前后的一小段，命中的词加底色；返回富文本。"""
    left, right = max(0, start - AROUND), min(len(text), max(end, start) + AROUND)
    if left <= 8:
        left = 0
    if len(text) - right <= 8:
        right = len(text)
    while 0 < left < start and text[left - 1].isascii() and text[left - 1].isalnum():
        left += 1
    while end < right < len(text) and text[right].isascii() and text[right].isalnum():
        right -= 1
    parts = ["…" if left else "", html.escape(text[left:start]),
             mark(html.escape(text[start:end])),
             html.escape(text[end:right]), "…" if right < len(text) else ""]
    return "".join(parts).replace("\n", " ")


def problem_text(candidate) -> str:
    """不能用的文件为什么不能用。"""
    facts = candidate.facts or {}
    return {
        "format": lambda: i18n.tr('不支持这种格式'),
        "too_large": lambda: i18n.tr('文件太大'),
        "unreadable": lambda: i18n.tr('文件读不出来，可能已损坏或加密'),
        "empty": lambda: i18n.tr('没有可以分析的文字'),
        "too_short": lambda: i18n.tr('字数太少，至少要 {v0} 字', v0="1,000"),
        "language": lambda: i18n.tr('不是项目的目标语言，不能用') if facts else i18n.tr('语言不符，不能用'),
        "duplicate": lambda: i18n.tr('项目里已经有这份资料'),
    }.get(candidate.problem, lambda: i18n.tr('不能用'))()


def note_text(candidate) -> str:
    """能用的文件做了哪些处理；没有特别的就说明文本类型。"""
    notes = candidate.notes or {}
    if candidate.format == "tmx":
        return i18n.tr('翻译记忆，只学译文一侧')
    if notes.get("short"):
        return i18n.tr('字数偏少，结果只供参考')
    if notes.get("skipped_sections"):
        return i18n.tr('已跳过：{v0}', v0=i18n.tr('、').join(notes["skipped_sections"][:4]))
    if notes.get("bilingual"):
        return i18n.tr('双语对照，只学译文')
    if notes.get("skipped_foreign"):
        return i18n.tr('已跳过 {v0} 段外文', v0=notes["skipped_foreign"])
    return genre_label(candidate.genre)
