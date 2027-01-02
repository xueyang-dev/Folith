"""把统计结果变成文风特点：标题、写给模型的翻译要求、依据。

统计值落在中间地带的项目不成特点，几份资料方向相反时也不成特点：宁可少说，
不替译者编一个风格。阈值是按常见译文估的，改动时要同时看 ``tests`` 里的样本。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .measures import family

GROUPS: Dict[str, str] = {"dialogue": "对话", "argument": "论证", "sentence": "句子",
                          "wording": "用词", "format": "体例"}
Wording = Optional[Tuple[str, str]]       # (标题, 翻译要求)


@dataclass(frozen=True)
class Rule:
    key: str
    group: str
    metric: str                # 统计数字的名称
    low: Optional[float]       # 不高于它时成立 ``below``
    high: Optional[float]      # 不低于它时成立 ``above``
    min_total: int             # 样本少于它不下结论
    below: Wording = None
    above: Wording = None
    opposite: str = ""         # 比例类特点在 ``below`` 时改报互补的比例，这是它的名称


_RATE_MIN = 5000
RULES: Tuple[Rule, ...] = (
    Rule("zh.say", "dialogue", "用“说”的比例", 0.35, 0.6, 20,
         ("引导词富于变化", "对话引导词按语气和场合选用，不必统一写成“说”；不添加原文没有的语气。"),
         ("引导词以“说”为主", "原文只写 said 一类的普通引导词时，优先用“说”，不为避免重复而换词。原文写明语气或音量时，照样译出。"),
         opposite="用其他引导词的比例"),
    Rule("zh.tag_after", "dialogue", "引导语在引语之后的比例", 0.35, 0.65, 20,
         ("先写谁说，再写说了什么", "译文语序允许时，把“某某说”放在引语前面。原文把引导语插在话中间、且停顿有作用时保留原位。"),
         ("引导语放在引语之后", "译文语序允许时，把“某某说”放在引语后面，不统一提到前面。"),
         opposite="引导语在引语之前的比例"),
    Rule("zh.question_ma", "dialogue", "是非问句不用“吗”的比例", 0.2, 0.55, 15,
         ("是非问句多用“吗”", "对话里的是非问句一般以“吗”收尾；有意用反问或语气省略时除外。"),
         ("问句常省去“吗”", "对话里的是非问句在语气清楚时可以省去“吗”，靠语序和问号表达疑问；可能引起误解时保留。"),
         opposite="是非问句用“吗”的比例"),
    Rule("zh.corner_quotes", "format", "使用直角引号的比例", None, 0.8, 20, None,
         ("引号用「」", "引语使用直角引号「」，引语中的引语用『』。项目另有标点规定时以规定为准。")),
    Rule("zh.particles", "dialogue", "每千字语气词", 1.5, 7.0, _RATE_MIN,
         ("语气词从简", "对话少加“啊、呀、呢、吧”等语气词，只在原文语气需要时使用。"),
         ("对话多用语气词", "对话可以用“啊、呀、呢、吧”等语气词带出口吻，但不改变原文的情绪强弱。")),
    Rule("any.sentence_length", "sentence", "叙述句平均长度", None, None, 40),
    Rule("zh.clauses", "sentence", "三个以上停顿的句子比例", 0.12, 0.4, 40,
         ("少把多个分句连成一句", "一句话里的分句不宜过多，可以在意思完整处断句；原文有意写成长句时保留其气势。"),
         ("多个分句用逗号连成一句", "意思连贯的动作和情状可以用逗号连成一句，不必逐个断成短句；意思仍要清楚。"),
         opposite="不超过两处停顿的句子比例"),
    Rule("zh.time_first", "sentence", "时间词在句首的比例", None, 0.65, 15, None,
         ("时间状语放在句首", "交代时间的词语一般提到句首；原文把时间留到句末以示强调时除外。")),
    Rule("zh.four", "wording", "每千字独立的四字短语", 1.0, 5.0, _RATE_MIN,
         ("少用四字短语", "少用四字短语和成语，优先用平实的说法；原文本身用了成语或套话时可以对应译出。"),
         ("常用四字短语", "可以用四字短语和成语增强节奏，但不能改变原意，也不连续堆叠。")),
    Rule("zh.passive", "wording", "每千字“被”字", 1.0, 3.5, _RATE_MIN,
         ("少用“被”字句", "被动意思优先用主动句或无标记的说法表达；需要突出承受者或遭遇时可以用“被”。"),
         ("不避“被”字句", "原文用被动、且承受者是叙述重点时，可以直接用“被”字句。")),
    Rule("zh.light_verbs", "wording", "每千字“进行”“予以”等", 0.3, 2.0, _RATE_MIN,
         ("少用“进行”“予以”", "直接用动词，少用“进行、予以、加以、作出”加名词的写法；固定的正式表述除外。"), None),
    Rule("zh.pronouns", "wording", "每千字“他”“她”“它”", 15.0, None, _RATE_MIN,
         ("少用“他”“她”“它”", "指代清楚时省去第三人称代词，或改用姓名、称谓；省去后会混淆人物时保留。"), None),
    Rule("any.exclamations", "wording", "每千字感叹号", 0.5, 4.0, _RATE_MIN,
         ("少用感叹号", "一般不主动加感叹号；原文有感叹号、且情绪确实强烈时保留。"),
         ("常用感叹号", "情绪强烈的话可以用感叹号，但不给平静的句子添加。")),
    Rule("any.dashes", "format", "每千字破折号", None, 3.0, _RATE_MIN, None,
         ("常用破折号", "插入说明和语气转折可以用破折号，不必一律改成逗号或括号。")),
    Rule("any.semicolons", "format", "每千字分号", None, 2.5, _RATE_MIN, None,
         ("常用分号", "并列或关系紧密的分句可以用分号连接，不必全部断成句号。")),
    Rule("zh.numbers", "format", "数字写成汉字的比例", 0.15, 0.85, 15,
         ("数字多用阿拉伯数字", "年份、数量和度量用阿拉伯数字；固定词语里的数字仍写汉字。"),
         ("数字多写成汉字", "年份、年龄和不大的数量用汉字书写；表格、精确测量值和编号仍用阿拉伯数字。"),
         opposite="用阿拉伯数字的比例"),
    Rule("zh.gloss", "format", "每千字括注原文", None, 0.8, _RATE_MIN, None,
         ("译名后括注原文", "重要的人名和术语首次出现时，在译名后用括号注明原文，之后不再重复。")),
    Rule("zh.hedge", "argument", "推测用“可能”的比例", None, 0.6, 12, None,
         ("推测多用“可能”", "原文表示推测时优先用“可能”；已经证实的结论不要额外弱化。")),
    Rule("zh.self", "argument", "自称用“本文”“笔者”等的比例", 0.2, 0.7, 12,
         ("自称多用“我们”", "作者自称时用“我们”，原文用单数第一人称、且指个人经历时除外。"),
         ("自称多用“本文”“笔者”", "作者自称时用“本文”“本研究”或“笔者”，少用“我们”。"),
         opposite="自称用“我们”的比例"),
    Rule("en.said", "dialogue", "用 said 的比例", 0.35, 0.6, 20,
         ("引导词富于变化", "对话引导词按语气选用 asked、replied、murmured 等，不必统一写成 said；不添加原文没有的语气。"),
         ("引导词以 said 为主", "原文用普通引导词时优先写 said，不为避免重复而换词。原文写明语气或音量时，照样译出。"),
         opposite="用其他引导词的比例"),
    Rule("en.contractions", "wording", "使用缩写形式的比例", 0.1, 0.6, 20,
         ("叙述中不用缩写形式", "叙述部分写 do not、it is，不写 don’t、it’s；人物对话不受此限。"),
         ("叙述中常用缩写形式", "叙述部分可以用 don’t、it’s 等缩写形式，语气保持自然。"),
         opposite="不用缩写形式的比例"),
    Rule("en.may", "argument", "推测用 may 的比例", None, 0.55, 12, None,
         ("推测多用 may", "原文表示推测时优先用 may。已经证实的发现用一般陈述，不要额外弱化。")),
    Rule("en.suggest", "argument", "用 suggest、indicate 的比例", None, 0.6, 8, None,
         ("陈述发现多用 suggest、indicate", "转述研究发现时优先用 suggest 或 indicate；原文明确说“证明”时按原意译出。")),
    Rule("en.however", "argument", "转折用 however 的比例", 0.2, 0.65, 10,
         ("转折少用 however", "句间转折优先用 but 或 yet，少用 however。"),
         ("转折多用 however", "句间转折优先用 however；同一句内的转折用 but。"),
         opposite="用 but、yet 等的比例"),
    Rule("en.voice", "sentence", "用 we 作主语的比例", 0.3, 0.6, 20,
         ("多用被动语态", "叙述研究做法和结果时可以用被动语态，不必都改成 we 作主语。"),
         ("多用 we 作主语", "叙述研究做法时优先用 we 作主语的主动句；施动者不明或不重要时可用被动。"),
         opposite="用被动语态的比例"),
    Rule("en.there_is", "sentence", "每千词 there is / there are", 1.0, None, _RATE_MIN,
         ("少用 there is / there are", "优先用实义动词作谓语，少用 there is / there are 开头的句子。"), None),
    Rule("en.oxford", "format", "列举末项前加逗号的比例", 0.15, 0.85, 10,
         ("列举不用牛津逗号", "三项以上列举时，and / or 前不加逗号；会产生歧义时除外。"),
         ("列举使用牛津逗号", "三项以上列举时，and / or 前加逗号。"),
         opposite="列举末项前不加逗号的比例"),
    Rule("en.percent", "format", "百分比写作 % 的比例", 0.15, 0.85, 8,
         ("百分比写作 percent", "正文中的百分比写 percent 或 per cent，不写 %；表格除外。"),
         ("百分比写作 %", "百分比写作数字加 %，不写 percent。"),
         opposite="百分比写作 percent 的比例"),
    Rule("en.british", "format", "英式拼写的比例", 0.1, 0.9, 8,
         ("使用美式拼写", "使用美式拼写（color、center、analyze）；专有名词和引文保持原样。"),
         ("使用英式拼写", "使用英式拼写（colour、centre、analyse）；专有名词和引文保持原样。"),
         opposite="美式拼写的比例"),
    Rule("ja.polite", "sentence", "句末用“です・ます”的比例", 0.1, 0.85, 40,
         ("句末用“だ・である”体", "叙述部分统一用“だ・である”体；人物对话按身份和场合处理。"),
         ("句末用“です・ます”体", "叙述部分统一用“です・ます”体；人物对话按身份和场合处理。"),
         opposite="句末用“だ・である”的比例"),
)
#: 句长的高低界线随语言而定：中文、日文按字，其他语言按词。
_LENGTH_BOUNDS = {"zh": (20, 38), "en": (15, 27), "ja": (25, 55), "other": (10, 26)}
#: 英文里分号和破折号本来就多，界线要高一些。
_ENGLISH_HIGH = {"any.semicolons": 5.0, "any.dashes": 4.0}
_SHORT = ("叙述句偏短", "叙述句以短句为主，长句可以在意思完整处断开；不要因此丢掉修饰和逻辑关系。")
_LONG = ("叙述句偏长", "可以保留较长的叙述句，不必拆成短句；主次关系要读得清楚。")
_RULE_BY_KEY = {rule.key: rule for rule in RULES}


def _bounds(rule: Rule, lang: str) -> Tuple[Optional[float], Optional[float], Wording, Wording]:
    if rule.key == "any.sentence_length":
        low, high = _LENGTH_BOUNDS[lang]
        return low, high, _SHORT, _LONG
    high = _ENGLISH_HIGH.get(rule.key, rule.high) if lang == "en" else rule.high
    return rule.low, high, rule.below, rule.above


def value_of(kind: str, hits: int, total: int) -> float:
    return (hits * 1000 if kind == "rate" else hits) / total if total else 0.0


def _direction(rule: Rule, lang: str, value: float) -> str:
    low, high, below, above = _bounds(rule, lang)
    if below and low is not None and value <= low:
        return "low"
    if above and high is not None and value >= high:
        return "high"
    return ""


def derive(sources: Sequence[Mapping[str, Any]], language: str) -> List[Dict[str, Any]]:
    """``sources``: ``[{"id", "analysis"}]``，只传已勾选的资料。

    特点的键带方向（``zh.passive.low``）：资料变化后方向反了，就是另一条特点，
    不会沿用用户对旧结论的停用或改写。
    """
    lang = family(language)
    traits = []
    for rule in RULES:
        parts = [(source["id"], source["analysis"]["measures"][rule.key]) for source in sources
                 if rule.key in source["analysis"]["measures"]]
        total = sum(part["total"] for _sid, part in parts)
        if not parts or total < rule.min_total:
            continue
        hits, kind = sum(part["hits"] for _sid, part in parts), parts[0][1]["kind"]
        value = value_of(kind, hits, total)
        direction = _direction(rule, lang, value)
        if not direction:
            continue
        opposed = {"low": "high", "high": "low"}[direction]
        if any(part["total"] >= rule.min_total
               and _direction(rule, lang, value_of(kind, part["hits"], part["total"])) == opposed
               for _sid, part in parts):
            continue
        _low, _high, below, above = _bounds(rule, lang)
        title, requirement = (below if direction == "low" else above) or ("", "")
        low_ratio = kind == "ratio" and direction == "low"
        counted = [(sid, part["total"] - part["hits"] if low_ratio else part["hits"], part["total"])
                   for sid, part in parts]
        hits = sum(count for _sid, count, _total in counted)
        traits.append({
            "key": f"{rule.key}.{direction}", "group": rule.group, "title": title,
            "requirement": requirement, "metric": rule.opposite if low_ratio else rule.metric, "kind": kind,
            "value": value_of(kind, hits, total), "hits": hits, "total": total,
            "by_source": [{"id": sid, "hits": count, "total": size, "value": value_of(kind, count, size)}
                          for sid, count, size in counted],
            # “少用”类特点没有正面例句，给出的是少数例外，界面要标明。
            "examples_are_exceptions": kind == "rate" and direction == "low",
            "examples": [[sid, *spot] for sid, part in parts
                         for spot in part["others" if low_ratio else "examples"]]})
    order = list(GROUPS)
    return sorted(traits, key=lambda trait: order.index(trait["group"]))


def is_known(key: str) -> bool:
    base, _, direction = str(key).rpartition(".")
    return base in _RULE_BY_KEY and direction in ("low", "high")
