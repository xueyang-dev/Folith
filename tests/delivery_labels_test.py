"""读者文件里的固定文字跟目标语言走；中文目标一字不改。"""
import io
import re
import sys
import zipfile
from pathlib import Path

import pytest
from docx import Document

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402,F401
from folith import delivery_labels, epub  # noqa: E402
from folith.engine import document_export as export  # noqa: E402

HAN = re.compile(r"[一-鿿]")
PAIRS = [{"source": "Le fogg.", "target": "The fog."}]


def _texts(buffer):
    doc = Document(io.BytesIO(buffer.getvalue()))
    cells = [c.text for t in doc.tables for r in t.rows for c in r.cells]
    return [p.text for p in doc.paragraphs] + cells


def _epub_text(target_lang, bilingual=False):
    state = {"filename": "book.txt", "target_lang": target_lang, "source_lang": "法语",
             "paras": ["Chapitre.", "Le fogg."],
             "pairs": [{"source": "Chapitre.", "target": "Chapter."},
                       {"source": "Le fogg.", "target": ""}]}
    build = epub.build_bilingual_epub if bilingual else epub.build_translation_epub
    data, _report = build(state, "Chapitre.\n\nLe fogg.".encode(), job_id="j")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return "".join(archive.read(n).decode("utf-8") for n in archive.namelist()
                       if n.endswith((".xhtml", ".opf", ".ncx")))


def test_chinese_docx_keeps_the_exact_words():
    for language in ("简体中文", "繁体中文", None):
        assert _texts(export.translations_to_word(PAIRS, language))[0] == "译文"
        texts = _texts(export.pairs_to_word(PAIRS, target_lang=language))
        assert "图例：生僻词/难词（#C00000）；专业名词（特殊译法）（#BF8F00）；翻译难点句（特别译法）（#008080）。" in texts
        assert "原文" in texts and "译文" in texts


def test_english_docx_has_no_chinese():
    assert _texts(export.translations_to_word(PAIRS, "English"))[0] == "Translation"
    texts = _texts(export.pairs_to_word(PAIRS, target_lang="English"))
    assert not HAN.search("".join(texts))
    assert "Source" in texts and any(t.startswith("Key: ") for t in texts)


@pytest.mark.parametrize("bilingual", [False, True])
def test_english_epub_has_no_chinese(bilingual):
    text = _epub_text("English", bilingual)
    assert not HAN.search(text), HAN.findall(text)
    assert "Table of Contents" in text and "Not yet translated" in text


def test_chinese_epub_keeps_the_exact_words():
    text = _epub_text("简体中文", True)
    for word in ("目录", "尚无译文", "（双语对照）", "正文"):
        assert word in text


def test_terms_workbook_headers_are_not_translated_text():
    openpyxl = pytest.importorskip("openpyxl")
    for workbook in (export.glossary_to_excel([{"source": "fogg", "target": "fog"}]),
                     export.dict_to_excel({"fogg": "fog"})):
        sheet = openpyxl.load_workbook(io.BytesIO(workbook.getvalue())).active
        assert not HAN.search("".join(str(c.value or "") for row in sheet for c in row))


def test_every_language_row_is_complete_and_unknown_falls_back_to_english():
    for row in delivery_labels._ROWS.values():
        assert len(row) == len(delivery_labels._FIELDS)
    assert delivery_labels.language_key("葡萄牙语") == "en"
    assert delivery_labels.language_key("中文") == "zh"
    assert delivery_labels.language_key("Français") == "fr"
