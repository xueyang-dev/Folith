"""在本机统计一份资料的文风。不调用模型。

每个统计项返回 ``hits`` / ``total`` 和若干例句位置：

* ``ratio``  ``total`` 处里有 ``hits`` 处；
* ``rate``   每千字（词）多少次，``total`` 是字（词）数；
* ``mean``   平均值，``hits`` 是总长，``total`` 是句数。

三种都可以在多份资料之间直接相加，所以勾选或取消一份资料不用重新统计。
例句只记段落下标和起止位置，不复制原文。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Sequence, Tuple

from folith.textual import language_tag
from folith.word_count import count_text

#: 统计口径变了就加一；旧结果会用保存的资料重算。
VERSION = 1
FICTION, ACADEMIC, GENERAL = "fiction", "academic", "general"
GENRES = (FICTION, ACADEMIC, GENERAL)
MAX_EXAMPLES = 12
_MASK = "\ufffc"
_RAW = "_all"                   # 全部位置，只在内存里用，不随结果保存

Hit = Tuple[int, int, int]      # (段落下标, 起, 止)


def family(language: str) -> str:
    """统计项按语言分三组；没有专门统计项的语言只统计通用项。"""
    primary = language_tag(str(language or "")).split("-", 1)[0].casefold()
    return {"zh": "zh", "yue": "zh", "zho": "zh", "cmn": "zh", "en": "en", "ja": "ja"}.get(primary, "other")


class Corpus:
    """一份资料的段落，以及各统计项共用的中间结果。"""

    def __init__(self, texts: Sequence[str], lang: str):
        self.texts = list(texts)
        self.lang = lang
        self.units = sum(count_text(text)["words"] for text in self.texts)
        quotes = _QUOTES_EN if lang == "en" else _QUOTES
        self.quotes: List[List[Tuple[int, int]]] = [
            [m.span() for m in quotes.finditer(text)] for text in self.texts]
        # 引号里的话用等长占位符盖住，位置不变，叙述和对话可以分开统计。
        self.narration = [quotes.sub(lambda m: _MASK * len(m.group()), text) for text in self.texts]
        self.dialogue = [_keep(text, spans) for text, spans in zip(self.texts, self.quotes)]

    def find(self, pattern: "re.Pattern[str]", texts: Iterable[str] | None = None, group: int = 0) -> List[Hit]:
        return [(i, *m.span(group)) for i, text in enumerate(self.texts if texts is None else texts)
                for m in pattern.finditer(text)]


_QUOTES = re.compile(r"“[^”]*”|「[^」]*」|『[^』]*』|«[^»]*»|„[^“”]*[“”]|\"[^\"\n]*\"")
_QUOTES_EN = re.compile(r"“[^”]*”|\"[^\"\n]*\"|(?<!\w)‘(?:[^’]|’(?=\w))*’(?!\w)")


def _keep(text: str, spans: List[Tuple[int, int]]) -> str:
    """只留下 ``spans`` 里的文字，其余用占位符盖住。"""
    parts, last = [], 0
    for start, end in spans:
        parts += [_MASK * (start - last), text[start:end]]
        last = end
    return "".join(parts) + _MASK * (len(text) - last)


def spread(hits: List[Hit], limit: int = MAX_EXAMPLES) -> List[List[int]]:
    """从全书均匀取几处，不只取开头；同一段只取一处。"""
    unique = list({hit[0]: hit for hit in reversed(hits)}.values())[::-1]
    step = max(1.0, len(unique) / limit)
    return [list(unique[int(i * step)]) for i in range(min(limit, len(unique)))]


def _ratio(hits: List[Hit], rest: List[Hit]) -> Dict[str, Any]:
    return {"hits": len(hits), "total": len(hits) + len(rest),
            "examples": spread(hits), "others": spread(rest), _RAW: (hits, rest)}


def _rate(corpus: Corpus, hits: List[Hit]) -> Dict[str, Any]:
    return {"hits": len(hits), "total": corpus.units, "examples": spread(hits), "others": [], _RAW: (hits, [])}


def _split(hits: List[Hit], corpus: Corpus, wanted: Callable[[str], bool]) -> Dict[str, Any]:
    yes, no = [], []
    for hit in hits:
        (yes if wanted(corpus.texts[hit[0]][hit[1]:hit[2]]) else no).append(hit)
    return _ratio(yes, no)


# ---------------------------------------------------------------- 句子

_SENTENCE = {"zh": re.compile(r"[^。！？…\n]+[。！？…]+[”」』]?"), "ja": re.compile(r"[^。！？…\n]+[。！？…]+[」』]?"),
             "other": re.compile(r"[^.!?…\n]+(?:\.(?=\w)[^.!?…\n]*)*[.!?…]+[”»\"’]?")}
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|St|Prof|vs|etc|cf|Fig|No|vol|pp?|al|e\.g|i\.e)|\b[A-Z])\.$")


def sentences(corpus: Corpus) -> List[Hit]:
    """叙述句；含引语的句子不算，句长才不会被对话带偏。"""
    pattern = _SENTENCE.get(corpus.lang, _SENTENCE["other"])
    found: List[Hit] = []
    for i, text in enumerate(corpus.narration):
        start = None
        for match in pattern.finditer(text):
            start = match.start() if start is None else start
            if pattern is _SENTENCE["other"] and _ABBREVIATION.search(match.group()):
                continue
            begin = start + len(text[start:match.end()]) - len(text[start:match.end()].lstrip())
            if _MASK not in text[begin:match.end()]:
                found.append((i, begin, match.end()))
            start = None
    return found


def _sentence_length(corpus: Corpus) -> Dict[str, Any]:
    lengths = [(hit, count_text(corpus.texts[hit[0]][hit[1]:hit[2]])["words"]) for hit in sentences(corpus)]
    lengths = [(hit, size) for hit, size in lengths if size >= 2]
    total = sum(size for _hit, size in lengths)
    mean = total / len(lengths) if lengths else 0
    near = [hit for hit, size in lengths if abs(size - mean) <= max(2, mean * 0.15)]
    return {"hits": total, "total": len(lengths), "examples": spread(near), "others": []}


def _many_clauses(corpus: Corpus) -> Dict[str, Any]:
    return _split(sentences(corpus), corpus, lambda text: len(re.findall("[，；：]", text)) >= 3)


# ---------------------------------------------------------------- 中文

_ZH_VERB = (r"(?:说|(?<![写寫忆憶述载載记記知])道|问|答|喊|叫|嚷|吼|嘟囔|嘀咕|咕哝|低语|耳语|回答|反问|追问|补充|解释|承认|宣布|回应|表示|"
            r"說|問|喊|嘟囔|低語|耳語|追問|補充|解釋|承認|宣佈|回應)(?:道|说|說|着|著|了)?")
_ZH_TAG_AFTER = re.compile(rf"(?<={_MASK})([^，。！？；：、{_MASK}\n]{{0,8}}?)({_ZH_VERB})(?=[，。：！？…；]|$)")
_ZH_TAG_BEFORE = re.compile(
    rf"(?:^|(?<=[，。！？；…{_MASK}\n]))([^。！？；{_MASK}\n]{{0,14}}?)({_ZH_VERB})[：:，,]?(?={_MASK})")
_ZH_QUESTION = re.compile(r"[^，。！？…；：“”「」『』\ufffc\n]+[？?]")
_ZH_OPEN_QUESTION = re.compile(r"什么|什麼|谁|誰|哪|怎|几|幾|多少|多久|多大|多远|为何|為何|何|啥|咋|呢|还是|還是"
                               r"|(.)[不没沒]\1|吧[？?]")
#: “那个？”“星期二？”这类残句本来就不带“吗”，不能算省略。
_ZH_CLAUSE = re.compile(r"[你您我他她]|[了过過吗嗎么麼嘛][？?]$")
_ZH_TIME = re.compile(r"(?:第二天|次日|翌日|当天|當天|那天|这天|這天|当晚|當晚|那晚|昨天|昨晚|今天|今晚|明天|早上|清晨|早晨|上午"
                      r"|中午|下午|傍晚|黄昏|黃昏|晚上|夜里|夜裡|半夜|凌晨|去年|当年|當年)(?:[^，。！？\ufffc]{0,4})")
_ZH_PASSIVE = re.compile(r"(?<![棉蚕絮毛])被(?![子褥单單窝窩罩套面告动動])")
_ZH_LIGHT_VERB = re.compile(r"(?:进行|進行|予以|加以|给予|給予|作出|做出|实施|實施)(?:了|着|过|過)?(?=[\u4e00-\u9fff])")
_ZH_FOUR = re.compile(r"(?:^|(?<=[，。！？；：、“「…]))([\u4e00-\u9fff]{4})(?=[，。！？；：、”」…]|$)")
_ZH_PLAIN = re.compile(r"[我你他她它们們您谁誰这這那哪的了着著过過吗嗎呢吧啊说說道问問是在有就也都还還很把被让讓叫给給]")
#: 译名常用字；四个字里有两个以上就当作人名地名。
_ZH_NAME = re.compile(r"[斯尔爾克拉德特里尼罗羅莱萊维維萨薩巴托卢盧伊娜亚亞姆杰傑弗格兰蘭贝貝夫洛迪塞诺諾恩顿頓]")
_ZH_PARTICLE = re.compile(r"[啊呀呢吧嘛啦哦噢喔哟唷呗](?=[，。！？…”」、]|$)")
_ZH_PRONOUN = re.compile(r"[他她它](?:们|們)?")
#: 年份和“一个、两次”的写法几乎没有选择余地，不计入。
_ZH_NUMBER = re.compile(
    r"(?:(?<![\d.,])\d{1,3}|[二三四五六七八九十百]*[十百][一二三四五六七八九十]*|[三四五六七八九])"
    r"(?=(?:多|几|幾)?(?:年(?!代)|个|個|天|岁|歲|人|次|公里|分钟|分鐘|小时|小時))")
_ZH_GLOSS = re.compile(r"[（(](?=[^）)]*[A-Za-z]{2})[A-Za-z\u00c0-\u024f0-9 .,'’\-:;&]+[）)]")
_ZH_HEDGE = re.compile(r"可能|也许|也許|或许|或許|似乎|大概|恐怕")
_ZH_SELF = re.compile(r"本文|本研究|本书|本書|本章|笔者|筆者|我们|我們|作者")


def _zh_tags(corpus: Corpus) -> Tuple[List[Hit], List[Hit]]:
    """对话引导词的位置：(在引语后, 在引语前)。一处只算一次。"""
    after = corpus.find(_ZH_TAG_AFTER, corpus.narration, 2)
    used = {hit[:2] for hit in after}
    before = [hit for hit in corpus.find(_ZH_TAG_BEFORE, corpus.narration, 2) if hit[:2] not in used]
    return after, before


def _zh_say(corpus: Corpus) -> Dict[str, Any]:
    after, before = _zh_tags(corpus)
    return _split(sorted(after + before), corpus, lambda verb: verb in ("说", "說", "说着", "说了"))


def _zh_ma(corpus: Corpus) -> Dict[str, Any]:
    questions = [hit for hit in corpus.find(_ZH_QUESTION, corpus.dialogue)
                 if not _ZH_OPEN_QUESTION.search(corpus.texts[hit[0]][hit[1]:hit[2]])
                 and _ZH_CLAUSE.search(corpus.texts[hit[0]][hit[1]:hit[2]])]
    return _split(questions, corpus, lambda text: not re.search(r"[吗嗎么麼嘛][？?]$", text))


def _zh_time(corpus: Corpus) -> Dict[str, Any]:
    first, later = [], []
    for i, begin, end in sentences(corpus):
        match = _ZH_TIME.search(corpus.texts[i], begin, end)
        if match:
            (first if match.start() - begin <= 2 else later).append((i, *match.span()))
    return _ratio(first, later)


def _zh_four(corpus: Corpus) -> Dict[str, Any]:
    return _rate(corpus, [hit for hit in corpus.find(_ZH_FOUR, group=1)
                          if not _ZH_PLAIN.search(corpus.texts[hit[0]][hit[1]:hit[2]])
                          and len(_ZH_NAME.findall(corpus.texts[hit[0]][hit[1]:hit[2]])) < 2])


# ---------------------------------------------------------------- 英文

_EN_SAID = (r"(?:said|asked|replied|answered|cried|whispered|shouted|muttered|murmured|exclaimed|added|declared|"
            r"remarked|observed|continued|returned|snapped|insisted|demanded|responded)")
_EN_TAG = re.compile(rf"(?<={_MASK})\s*(?:[\w.’']+\s){{0,3}}?({_EN_SAID})\b|\b({_EN_SAID})\b[^.!?{_MASK}]{{0,20}}[,:]\s*(?={_MASK})")
_EN_HEDGE = re.compile(r"\b(?:may|might|could|perhaps|possibly|probably)\b(?! \d)")
_EN_REPORT = re.compile(r"\b(?:suggest|indicat|demonstrat|prov|confirm|show)(?:e[sd]?|s|ed|n|ing|es)?\b(?=\s+that\b)", re.I)
_EN_CONTRAST = re.compile(r"\b(?:however|nevertheless|nonetheless|yet)\b(?=,)|(?:^|(?<=[.!?] ))(?:But|Yet)\b", re.I)
_EN_THERE = re.compile(r"\bthere\s+(?:is|are|was|were)\b", re.I)
_EN_WE = re.compile(r"\b[Ww]e\s+(?:\w+ly\s+)?(?!are\b|were\b|have been\b)[a-z]+\b")
_EN_PASSIVE = re.compile(r"\b(?:is|are|was|were|been|being)\s+(?:\w+ly\s+)?(?:\w{3,}ed|done|given|taken|shown|made|found"
                         r"|drawn|chosen|known|held|kept|built|written|seen)\b")
#: 只认单词并列（red, white and blue）；“However, he came and went” 不是列举。
_EN_SERIES = re.compile(r"(?<![.!?] )(?<!^)\b[a-z]+, (?!(?:he|she|it|they|we|you|who|which|that|this|there|then|and|or|but)\b)"
                        r"[a-z]+(,?) (?:and|or) (?=[a-z])")
_EN_PERCENT = re.compile(r"\d\s?(?:%|percent\b|per cent\b)")
_EN_SHORT = re.compile(r"\b(?:\w+n[’']t|(?:I|you|we|they)[’'](?:m|re|ve|ll|d)|(?:he|she|it|that|there)[’'](?:s|ll|d))\b", re.I)
_EN_FULL = re.compile(r"\b(?:do|does|did|is|are|was|were|have|has|had|would|could|should|can|will)\s?not\b"
                      r"|\b(?:I am|(?:you|we|they) are|(?:I|you|we|they) have|(?:I|you|he|she|it|we|they) will"
                      r"|(?:he|she|it|that|there) is)\b", re.I)
_BRITISH = r"(?:colou|honou|behaviou|favou|labou|neighbou|harbou|rumou)r\w*|(?:cent|theat|lit|fib|met)re(?:s|d)?|grey\w*|(?:travell|cancell|modell|labell)(?:ed|ing|er)\w*|defence|analys(?:e[sd]?|ing)"
_AMERICAN = r"(?:col|hon|behavi|fav|lab|neighb|harb|rum)or(?:s|ed|ing|ite|ites|able|al|ful)?|(?:cent|theat|lit|fib|met)er(?:s|ed)?|gray\w*|(?:travel|cancel|model|label)(?:ed|ing|er)\w*|defense|analyz(?:e[sd]?|ing)"
_EN_SPELLING = re.compile(rf"\b(?:{_BRITISH}|{_AMERICAN})\b", re.I)


def _en_tags(corpus: Corpus) -> List[Hit]:
    return [(i, *m.span(1 if m.group(1) else 2)) for i, text in enumerate(corpus.narration)
            for m in _EN_TAG.finditer(text)]


def _en_voice(corpus: Corpus) -> Dict[str, Any]:
    active, passive = [], []
    for i, begin, end in sentences(corpus):
        found = _EN_WE.search(corpus.texts[i], begin, end)
        other = _EN_PASSIVE.search(corpus.texts[i], begin, end)
        if found:
            active.append((i, *found.span()))
        elif other:
            passive.append((i, *other.span()))
    return _ratio(active, passive)


# ---------------------------------------------------------------- 统计项目表

_EXCLAIM = re.compile(r"[！!]+")
_DASH = re.compile(r"——|—|–(?=\s)")
_SEMICOLON = re.compile(r"[；;]")
_JA_POLITE = re.compile(r"(?:です|ます|でした|ました|ません|でしょう|ましょう)(?=[。！？])")
_JA_PLAIN = re.compile(r"(?:だ|である|だった|であった|ない|なかった|[うくすつぬむるた])(?=[。！？])")
_CORNER = re.compile(r"[“「『]")
_ALL = frozenset(GENRES)
_STORY = frozenset({FICTION})
_PAPER = frozenset({ACADEMIC})
_Measure = Callable[[Corpus], Dict[str, Any]]


def _ja_ending(corpus: Corpus) -> Dict[str, Any]:
    polite = corpus.find(_JA_POLITE, corpus.narration)
    ends = {(hit[0], hit[2]) for hit in polite}
    return _ratio(polite, [h for h in corpus.find(_JA_PLAIN, corpus.narration) if (h[0], h[2]) not in ends])


#: 键 -> (类型, 适用文本类型, 统计函数)。键的前缀决定适用语言；``any`` 适用所有语言。
MEASURES: Dict[str, Tuple[str, frozenset, _Measure]] = {
    "zh.say": ("ratio", _STORY, _zh_say),
    "zh.tag_after": ("ratio", _STORY, lambda c: _ratio(*_zh_tags(c))),
    "zh.question_ma": ("ratio", _STORY, _zh_ma),
    "zh.corner_quotes": ("ratio", _STORY, lambda c: _split(c.find(_CORNER), c, lambda t: t == "「")),
    "zh.particles": ("rate", _STORY, lambda c: _rate(c, c.find(_ZH_PARTICLE))),
    "any.sentence_length": ("mean", _ALL, _sentence_length),
    "zh.clauses": ("ratio", _ALL, _many_clauses),
    "zh.time_first": ("ratio", _STORY, _zh_time),
    "zh.four": ("rate", _ALL, _zh_four),
    "zh.passive": ("rate", _ALL, lambda c: _rate(c, c.find(_ZH_PASSIVE))),
    "zh.light_verbs": ("rate", _ALL, lambda c: _rate(c, c.find(_ZH_LIGHT_VERB))),
    "zh.pronouns": ("rate", _STORY, lambda c: _rate(c, c.find(_ZH_PRONOUN))),
    "any.exclamations": ("rate", frozenset({FICTION, GENERAL}), lambda c: _rate(c, c.find(_EXCLAIM))),
    "any.dashes": ("rate", _ALL, lambda c: _rate(c, c.find(_DASH))),
    "any.semicolons": ("rate", _ALL, lambda c: _rate(c, c.find(_SEMICOLON))),
    "zh.numbers": ("ratio", _ALL, lambda c: _split(c.find(_ZH_NUMBER), c, lambda t: not t.isascii())),
    "zh.gloss": ("rate", frozenset({ACADEMIC, GENERAL}), lambda c: _rate(c, c.find(_ZH_GLOSS))),
    "zh.hedge": ("ratio", _PAPER, lambda c: _split(c.find(_ZH_HEDGE), c, lambda t: t == "可能")),
    "zh.self": ("ratio", _PAPER, lambda c: _split(c.find(_ZH_SELF), c, lambda t: t not in ("我们", "我們"))),
    "en.said": ("ratio", _STORY, lambda c: _split(_en_tags(c), c, lambda t: t.lower() == "said")),
    "en.contractions": ("ratio", _ALL, lambda c: _ratio(c.find(_EN_SHORT, c.narration), c.find(_EN_FULL, c.narration))),
    "en.may": ("ratio", _PAPER, lambda c: _split(c.find(_EN_HEDGE), c, lambda t: t == "may")),
    "en.suggest": ("ratio", _PAPER, lambda c: _split(
        c.find(_EN_REPORT), c, lambda t: t.lower().startswith(("suggest", "indicat")))),
    "en.however": ("ratio", _PAPER, lambda c: _split(c.find(_EN_CONTRAST), c, lambda t: t.lower() == "however")),
    "en.voice": ("ratio", _PAPER, _en_voice),
    "en.there_is": ("rate", _ALL, lambda c: _rate(c, c.find(_EN_THERE))),
    "en.oxford": ("ratio", _ALL, lambda c: _split(c.find(_EN_SERIES), c, lambda t: bool(re.search(", (?:and|or) $", t)))),
    "en.percent": ("ratio", frozenset({ACADEMIC, GENERAL}), lambda c: _split(c.find(_EN_PERCENT), c, lambda t: "%" in t)),
    "en.british": ("ratio", _ALL, lambda c: _split(
        c.find(_EN_SPELLING), c, lambda t: bool(re.fullmatch(_BRITISH, t, re.I)))),
    "ja.polite": ("ratio", _ALL, _ja_ending),
}


def applies(key: str, lang: str, genre: str) -> bool:
    return key.split(".", 1)[0] in ("any", lang) and genre in MEASURES[key][1]


_YEAR = re.compile(r"(?<!\d)1\d{3}(?=年|\b)")
_PAPER_MARK = {
    "zh": re.compile(r"本文|本研究|研究表明|研究发现|显著|样本|综上|如[图表]|[图表]\s?\d|[（(][^（）()]{0,20}(?:19|20)\d\d[a-z]?[）)]|\[\d+\]"),
    "en": re.compile(r"\bet al\b|\bthis (?:study|paper|article)\b|\bsignificant(?:ly)?\b|\b(?:Table|Figure|Fig\.) \d"
                     r"|\((?:[^()]{0,40})(?:19|20)\d\d[a-z]?\)|\[\d+\]|\bhypothes[ie]s\b", re.I)}


def guess_genre(corpus: Corpus) -> str:
    """小说看对话引导词，论文看引文标注和论文用语；都不明显就是一般文章。"""
    if not corpus.units:
        return GENERAL
    per = 1000 / corpus.units
    tags = sum(map(len, _zh_tags(corpus))) if corpus.lang == "zh" else len(_en_tags(corpus))
    spoken = sum(e - s for spans in corpus.quotes for s, e in spans) / max(1, sum(map(len, corpus.texts)))
    mark = _PAPER_MARK.get(corpus.lang)
    if mark and len(corpus.find(mark)) * per >= 2 and tags * per < 1:
        return ACADEMIC
    if len(corpus.find(_YEAR)) * per >= 1:      # 引语很多的历史、传记不是小说
        return GENERAL
    if (corpus.lang in ("zh", "en") and tags * per >= 0.8) or spoken >= 0.2:
        return FICTION
    return GENERAL


def analyse(texts: Sequence[str], language: str, genre: str = "") -> Dict[str, Any]:
    """统计一份资料。``genre`` 省略时自动判断。结果里没有原文。"""
    lang = family(language)
    corpus = Corpus(texts, lang)
    genre = genre if genre in GENRES else guess_genre(corpus)
    return {"version": VERSION, "lang": lang, "genre": genre, "units": corpus.units,
            "measures": {key: {"kind": kind, **{k: v for k, v in measure(corpus).items() if k != _RAW}}
                         for key, (kind, _genres, measure) in MEASURES.items() if applies(key, lang, genre)}}


def occurrences(text: str, key: str, language: str, *, other: bool = False) -> List[List[int]]:
    """一段译文里这个统计项的全部位置；``other`` 取比例的另一半。平均值类没有位置。"""
    raw = MEASURES[key][2](Corpus([text], family(language))).get(_RAW, ((), ()))
    return [[start, end] for _segment, start, end in raw[other]]
