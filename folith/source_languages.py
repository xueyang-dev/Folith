"""原文语言目录：用户在「准备」页选择（或由智能画像识别）的原文语言。

每一项是 (保存值, 英文名, Tesseract 代码)：

* **保存值**写进任务的 ``source_lang``，用语言自己的写法（与目标语言列表一致）；
* **英文名**写进视觉模型的读页提示词。共用一套字母的语言（阿拉伯语 / 乌尔都语 /
  波斯语 / 维吾尔语）只看字形很容易互相混淆，明确告诉模型"这一页是哪种语言"
  能减少把一种语言的拼写转成另一种的错误；
* **Tesseract 代码**给本机 OCR 选语言包（本机没有该语言包时由 OCR 层明确报错）。

空值表示"自动识别"：不给模型任何语言提示，行为与以前一致。
"""
from __future__ import annotations

from typing import Optional, Tuple

from folith.textual import normalize_language

SOURCE_LANGUAGES: Tuple[Tuple[str, str, str], ...] = (
    ("English", "English", "eng"),
    ("简体中文", "Simplified Chinese", "chi_sim"),
    ("繁体中文", "Traditional Chinese", "chi_tra"),
    ("日本語", "Japanese", "jpn"),
    ("한국어", "Korean", "kor"),
    ("Deutsch", "German", "deu"),
    ("Français", "French", "fra"),
    ("Español", "Spanish", "spa"),
    ("Italiano", "Italian", "ita"),
    ("Português", "Portuguese", "por"),
    ("Русский", "Russian", "rus"),
    ("Nederlands", "Dutch", "nld"),
    ("Polski", "Polish", "pol"),
    ("Українська", "Ukrainian", "ukr"),
    ("Tiếng Việt", "Vietnamese", "vie"),
    ("Türkçe", "Turkish", "tur"),
    ("العربية", "Arabic", "ara"),
    ("اردو", "Urdu", "urd"),
    ("فارسی", "Persian", "fas"),
    ("ئۇيغۇرچە", "Uyghur", "uig"),
    ("עברית", "Hebrew", "heb"),
)

#: 识别结果里常见的别名（中文名 / 英文名 / 代码）→ 保存值。
_ALIASES = {
    "英语": "English", "英文": "English", "en": "English",
    "中文": "简体中文", "汉语": "简体中文", "简体中文": "简体中文", "zh": "简体中文",
    "zh-cn": "简体中文", "chinese": "简体中文",
    "繁體中文": "繁体中文", "zh-tw": "繁体中文",
    "日语": "日本語", "日文": "日本語", "ja": "日本語",
    "韩语": "한국어", "韩文": "한국어", "ko": "한국어",
    "德语": "Deutsch", "de": "Deutsch", "法语": "Français", "fr": "Français",
    "西班牙语": "Español", "es": "Español", "意大利语": "Italiano", "it": "Italiano",
    "葡萄牙语": "Português", "pt": "Português", "俄语": "Русский", "ru": "Русский",
    "荷兰语": "Nederlands", "荷兰文": "Nederlands", "dutch": "Nederlands", "nl": "Nederlands", "nld": "Nederlands", "nederlands": "Nederlands",
    "波兰语": "Polski", "波兰文": "Polski", "polish": "Polski", "pl": "Polski", "pol": "Polski", "polski": "Polski",
    "乌克兰语": "Українська", "乌克兰文": "Українська", "ukrainian": "Українська", "uk": "Українська", "ukr": "Українська", "українська": "Українська",
    "越南语": "Tiếng Việt", "越南文": "Tiếng Việt", "vietnamese": "Tiếng Việt", "vi": "Tiếng Việt", "vie": "Tiếng Việt", "tiếng việt": "Tiếng Việt", "tieng viet": "Tiếng Việt",
    "土耳其语": "Türkçe", "tr": "Türkçe", "turkish": "Türkçe", "tur": "Türkçe", "turkce": "Türkçe", "türkçe": "Türkçe",
    "阿拉伯语": "العربية", "ar": "العربية", "ara": "العربية", "arabic": "العربية", "arab": "العربية", "现代标准阿拉伯语": "العربية",
    "modern standard arabic": "العربية",
    "乌尔都语": "اردو", "ur": "اردو", "urd": "اردو", "urdu": "اردو",
    "波斯语": "فارسی", "fa": "فارسی", "fas": "فارسی", "farsi": "فارسی", "persian": "فارسی",
    "维吾尔语": "ئۇيغۇرچە", "ug": "ئۇيغۇرچە", "uig": "ئۇيغۇرچە", "uyghur": "ئۇيغۇرچە", "维文": "ئۇيغۇرچە",
    "希伯来语": "עברית", "he": "עברית", "heb": "עברית", "hebrew": "עברית",
}


def _index() -> dict:
    table = {}
    for value, english, code in SOURCE_LANGUAGES:
        for key in (value, english, code):
            table[normalize_language(key)] = value
    for alias, value in _ALIASES.items():
        table[normalize_language(alias)] = value
    return table


def match(text) -> str:
    """把识别结果 / 旧记录里的语言名对到目录里的保存值；对不上返回空串（不猜）。"""
    return _index().get(normalize_language(text), "")


def english_name(value) -> str:
    """保存值 → 写进读页提示词的英文名；不在目录里返回空串（不给模型猜来的提示）。"""
    key = match(value)
    for saved, english, _code in SOURCE_LANGUAGES:
        if saved == key:
            return english
    return ""


def ocr_code(value) -> Optional[str]:
    """保存值 → Tesseract 语言代码；不在目录里返回 ``None``。"""
    key = match(value)
    for saved, _english, code in SOURCE_LANGUAGES:
        if saved == key:
            return code
    return None


def display_name(value) -> str:
    """界面显示：语言自称 + 英文名（"اردو · Urdu"），让不认识这种文字的人也能认出来。"""
    key = match(value)
    for saved, english, _code in SOURCE_LANGUAGES:
        if saved == key:
            return saved if saved == english else f"{saved} · {english}"
    return str(value or "").strip()


_LATIN_WORDS = {
    "English": frozenset("""
        the and of to in is was that he she it his her with for as on at by not
        but this from had were said would could have be there their they we you
        i an are or which when who will one all has more about into than them
        then some so up out if no like can other how our your its did do does
        been being also just very what where why how many much over after before
        """.split()),
    "Français": frozenset("""
        le les des du une un et est que qui dans pour pas sur avec il elle ils
        elles aux ce cette sont mais ou où comme plus nous vous je tu son sa ses
        au se ne par leur leurs été être avait faire aussi tout tous dont entre
        après avant sans sous chez très bien encore toujours jamais rien chaque
        autre même depuis pendant lorsque quand
        """.split()),
    "Deutsch": frozenset("""
        der die das den dem des ein eine einen einem einer und ist nicht mit von
        zu im als auch es sich auf für war wie bei aus dass er sie ich wir aber
        oder wenn noch nach über unter wurde werden hat haben hatte sein seine
        seinem ihren ihrer ihres zum zur vom beim durch gegen ohne um nur schon
        sehr mehr kann müssen soll will wird sind waren gibt nachdem während wegen
        """.split()),
    "Español": frozenset("""
        el los las del que y en un una es por para con no se su sus al lo como
        más pero está son era fue había este esta estos estas entre cuando donde
        muy también sin sobre desde hasta todo todos cada otro otra hay ser estar
        tiene tienen puede pueden porque aunque mientras después antes entonces
        siempre nunca nada solo mismo misma
        """.split()),
    "Italiano": frozenset("""
        il lo la gli le di del dello della dei degli delle che e è in un uno una
        per con non si da dal dalla al allo alla ai agli alle come più ma sono
        era questo questa questi queste anche essere avere ha hanno fu nel nella
        nei negli nelle sul sulla tra fra senza dopo prima quando dove perché
        molto tutto tutti ogni altro altra ancora sempre mai niente
        """.split()),
    "Português": frozenset("""
        o os as do da dos das que e em um uma para com não se por mais como mas
        foi era são este esta estes estas entre quando onde muito também sem
        sobre desde até todo todos cada outro outra há ser estar tem têm pode
        podem porque embora depois antes então sempre nunca nada só mesmo mesma
        pelo pela pelos pelas no na nos nas ao aos à às
        """.split()),
    "Nederlands": frozenset("""
        de het een en van dat op te met voor niet zijn er maar om als bij
        uit ook nog naar aan dit deze werd was worden heeft hebben had kan konden
        moet zullen over onder tussen door zonder na voor tegen omdat terwijl
        wanneer waar hoe wat wie veel meer alles iedere andere steeds nooit
        niets alleen zelfde
        """.split()),
    "Polski": frozenset("""
        i w na z do że nie jest się to jak po od za ale dla przez przy oraz ten
        ta te jego jej ich był była było być ma mają może można tylko już jeszcze
        bardzo także również jednak ponieważ gdy kiedy gdzie który która które
        których tym tego tej temu pod nad przed między bez około według
        """.split()),
    "Türkçe": frozenset("""
        ve bir bu da de için ile çok daha gibi olarak ama her sonra kadar en ne
        var yok olan oldu olduğu değil mi mı mu mü ben sen o biz siz onlar onun
        bunun şu ya veya fakat ancak çünkü eğer ise hem hep hiç bütün bazı başka
        kendi böyle şöyle öyle
        """.split()),
    "Tiếng Việt": frozenset("""
        và là của có không được trong cho với này đó một những các người đến từ
        đã đang sẽ khi nhưng hoặc nếu vì nên về ra vào lên xuống cũng rất nhiều
        ít tất cả mọi mỗi khác cùng lại nữa chưa chẳng đâu nào sao thế vậy
        """.split()),
}
_LATIN_CHARS = {
    "Français": "œæ",
    "Deutsch": "ß",
    "Español": "ñ¿¡",
    "Português": "ãõ",
    "Polski": "ąćęłńóśźż",
    "Türkçe": "ğış",
    "Tiếng Việt": "ăđơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỷỹýỵ",
}
_TRADITIONAL_HINTS = frozenset(
    "們這來個時說國學語體書點為與對開關後裏麼樣發現實處應該讓還隻幾萬與")


def _detect_script_counts(text: str) -> tuple[int, int, int, int]:
    latin = han = kana = hangul = 0
    for char in text:
        code = ord(char)
        if 0x4E00 <= code <= 0x9FFF:
            han += 1
        elif 0x3040 <= code <= 0x30FF:
            kana += 1
        elif 0xAC00 <= code <= 0xD7AF:
            hangul += 1
        elif ("A" <= char <= "Z") or ("a" <= char <= "z") \
                or 0x00C0 <= code <= 0x024F:
            latin += 1
    return latin, han, kana, hangul


def _detect_latin(text: str) -> str:
    import re

    lowered = text.casefold()
    words = re.findall(r"[^\W\d_]+", lowered)
    scores: dict[str, int] = {}
    for language, hints in _LATIN_CHARS.items():
        scores[language] = sum(2 for char in hints if char in lowered)
    for language, stopwords in _LATIN_WORDS.items():
        hits = sum(1 for word in words if word in stopwords)
        scores[language] = scores.get(language, 0) + hits
    best_lang, best_score = max(scores.items(), key=lambda item: item[1])
    english_score = scores.get("English", 0)
    if best_score <= 0:
        return "English"
    if best_lang != "English" and best_score >= 2 and best_score > english_score:
        return best_lang
    return "English"


def detect(value) -> str:
    """Best-effort deterministic source language from imported text."""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = "\n".join(str(part or "") for part in value or ())
        except TypeError:
            text = str(value or "")
    sample = text[:20000]
    if not sample.strip():
        return ""
    latin, han, kana, hangul = _detect_script_counts(sample)
    kana_total = kana
    if hangul > max(latin, han) and hangul > 0:
        return "한국어"
    if kana_total > 0 and (han + kana_total) > max(latin, hangul):
        return "日本語"
    if han > max(latin, kana, hangul) and han > 0:
        traditional = sum(1 for char in sample if char in _TRADITIONAL_HINTS)
        return "繁体中文" if traditional > max(2, han // 50) else "简体中文"
    if any("\u0590" <= char <= "\u05FF" for char in sample):
        return "עברית"
    if any("\u0600" <= char <= "\u06FF" for char in sample):
        if any(char in sample for char in "ېۆۈۇڭ"):
            return "ئۇيغۇرچە"
        if any(char in sample for char in "ٹڈڑںےۓ"):
            return "اردو"
        if any(char in sample for char in "پچژگ") or any(
                word in sample for word in ("است", "که", "می", "برای")):
            return "فارسی"
        return "العربية"
    if any("\u0400" <= char <= "\u04FF" for char in sample):
        if any(char in sample for char in "їєґЇЄҐ"):
            return "Українська"
        return "Русский"
    if latin > 0 and latin >= max(han, kana, hangul):
        return _detect_latin(sample)
    if han > 0:
        traditional = sum(1 for char in sample if char in _TRADITIONAL_HINTS)
        return "繁体中文" if traditional > max(2, han // 50) else "简体中文"
    return ""


def detect_language(value) -> str:
    """Public alias for :func:`detect`."""
    return detect(value)


def detect_from_bytes(filename: str, data: bytes) -> str:
    """Extract text cheaply from plain-text/DOCX imports for source detection."""
    suffix = str(filename or "").lower().rsplit(".", 1)[-1]
    try:
        if suffix in {"txt", "md", "markdown"}:
            return detect(bytes(data or b"").decode("utf-8", errors="ignore"))
        if suffix == "docx":
            import html
            import io
            import re
            import zipfile

            with zipfile.ZipFile(io.BytesIO(bytes(data or b""))) as archive:
                xml = archive.read("word/document.xml").decode("utf-8", errors="ignore")
            texts = [html.unescape(item) for item in
                     re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml)]
            return detect(" ".join(texts))
    except Exception:  # noqa: BLE001 - malformed/unsupported input stays unknown
        return ""
    return ""


def ensure_state_language(state) -> str:
    """Fill ``state["source_lang"]`` from imported paragraphs when it is empty."""
    if not isinstance(state, dict):
        return ""
    current = str(state.get("source_lang") or "").strip()
    if current:
        return match(current) or current
    detected = detect(state.get("paras") or [])
    if detected:
        state["source_lang"] = detected
        state["source_lang_source"] = "detected"
    return detected
