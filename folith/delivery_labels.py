"""读者拿到的文件里，程序自己写进去的那几个词：跟目标语言走，不跟界面语言走。

中文目标（和没有记录目标语言的旧任务）保持原来的文字，一字不改。其他语言没有
对应的一栏时用英文。
"""
from __future__ import annotations

from typing import Any, Dict

from . import ocr_language as _languages

_FIELDS = ("translation", "source", "target", "legend", "rare", "domain", "hard",
           "joiner", "end", "bilingual", "body", "image_alt", "missing",
           "cover_alt", "contents", "cover", "merged_hidden")

_ROWS = {
    "zh": ("译文", "原文", "译文", "图例：", "生僻词/难词", "专业名词（特殊译法）",
           "翻译难点句（特别译法）", "；", "。", "（双语对照）", "正文", "原文插图",
           "尚无译文", "原书封面", "目录", "封面",
           "该段与目录中的隐藏项合并过，无法保真拆分，已省略（未重新显示隐藏内容）"),
    "en": ("Translation", "Source", "Translation", "Key: ", "Rare or difficult words",
           "Proper nouns and terms (special renderings)",
           "Difficult sentences (special renderings)", "; ", ".", " (Bilingual)",
           "Text", "Original illustration", "Not yet translated", "Original cover",
           "Table of Contents", "Cover",
           "A paragraph merged with an item hidden from the contents could not be "
           "separated faithfully and was left out."),
    "ja": ("訳文", "原文", "訳文", "凡例：", "難語", "固有名詞・専門用語（特殊な訳し方）",
           "翻訳が難しい文（特別な訳し方）", "；", "。", "（対訳）", "本文", "原書の挿絵",
           "未翻訳", "原書の表紙", "目次", "表紙",
           "目次で非表示の項目と結合されていた段落は、正確に分けられないため省略しました。"),
    "ko": ("번역문", "원문", "번역문", "범례: ", "어려운 단어", "고유명사·전문용어(특수 번역)",
           "번역이 까다로운 문장(특별 번역)", "; ", ".", " (대역)", "본문", "원서 삽화",
           "아직 번역되지 않음", "원서 표지", "차례", "표지",
           "목차에서 숨긴 항목과 합쳐진 문단은 정확히 나눌 수 없어 생략했습니다."),
    "fr": ("Traduction", "Original", "Traduction", "Légende : ", "Mots rares ou difficiles",
           "Noms propres et termes (traductions particulières)",
           "Phrases difficiles (traductions particulières)", " ; ", ".", " (Bilingue)",
           "Texte", "Illustration d’origine", "Pas encore traduit", "Couverture d’origine",
           "Table des matières", "Couverture",
           "Un paragraphe fusionné avec un élément masqué du sommaire n’a pas pu être "
           "séparé fidèlement et a été omis."),
    "de": ("Übersetzung", "Original", "Übersetzung", "Legende: ",
           "Seltene oder schwierige Wörter", "Eigennamen und Begriffe (besondere Wiedergabe)",
           "Schwierige Sätze (besondere Wiedergabe)", "; ", ".", " (Zweisprachig)",
           "Text", "Originalabbildung", "Noch nicht übersetzt", "Originalumschlag",
           "Inhaltsverzeichnis", "Umschlag",
           "Ein Absatz, der mit einem im Inhalt ausgeblendeten Eintrag verschmolzen war, "
           "ließ sich nicht getreu trennen und wurde ausgelassen."),
    "es": ("Traducción", "Original", "Traducción", "Leyenda: ", "Palabras raras o difíciles",
           "Nombres propios y términos (traducciones especiales)",
           "Frases difíciles (traducciones especiales)", "; ", ".", " (Bilingüe)",
           "Texto", "Ilustración original", "Aún sin traducir", "Cubierta original",
           "Índice", "Cubierta",
           "Se ha omitido un párrafo unido a un elemento oculto del índice porque no se "
           "podía separar fielmente."),
    "ru": ("Перевод", "Оригинал", "Перевод", "Обозначения: ", "Редкие и трудные слова",
           "Имена собственные и термины (особый перевод)",
           "Трудные предложения (особый перевод)", "; ", ".", " (Параллельный текст)",
           "Текст", "Иллюстрация оригинала", "Ещё не переведено", "Обложка оригинала",
           "Содержание", "Обложка",
           "Абзац, объединённый со скрытым пунктом оглавления, нельзя было разделить "
           "без искажений, поэтому он пропущен."),
    "ar": ("الترجمة", "الأصل", "الترجمة", "مفتاح الألوان: ", "كلمات نادرة أو صعبة",
           "أسماء أعلام ومصطلحات (ترجمة خاصة)", "جمل صعبة (ترجمة خاصة)", "؛ ", ".",
           " (ثنائي اللغة)", "النص", "صورة من الأصل", "لم يُترجم بعد", "غلاف الأصل",
           "جدول المحتويات", "الغلاف",
           "حُذفت فقرة مدمجة مع عنصر مخفي من المحتويات لتعذّر فصلها بأمانة."),
}


def language_key(target_lang: Any) -> str:
    label = str(target_lang or "").strip()
    if not label:
        return "zh"
    resolved = _languages.try_resolve_ocr_language(label)
    key = resolved.keys[0] if resolved is not None and resolved.keys else label
    key = key.lower().split("-")[0]
    if key in _ROWS:
        return key
    if "中" in label or "汉" in label or "chinese" in label.lower():
        return "zh"
    return "en"


def labels(target_lang: Any) -> Dict[str, str]:
    return dict(zip(_FIELDS, _ROWS[language_key(target_lang)]))
