"""#1230: page furniture and page-break joins on the OCR path.

The synthetic page copies a scan with wide margins: the running head starts at
19% of the page height and the page number ends at 81%, far from the paper edge.
"""
from __future__ import annotations

import pytest

from folith.ocr_furniture import body_paragraphs

WIDTH, HEIGHT = 458.0, 726.0
LEFT, RIGHT = 92, 366
FILL = "a full line of ordinary body text that reaches the margin"


def line(text, y, *, x0=LEFT, x1=RIGHT, size=11):
    return {"text": text, "confidence": 90.0, "bbox_pdf": [x0, y, x1, y + size]}


def block(*lines, known=True):
    joined = ""
    for item in lines:
        joined = f"{joined} {item['text']}".strip()
    boxes = [item["bbox_pdf"] for item in lines]
    return {"text": joined, "confidence": 90.0, "geometry_known": known,
            "bbox_pdf": [min(b[0] for b in boxes), min(b[1] for b in boxes),
                         max(b[2] for b in boxes), max(b[3] for b in boxes)] if known else None,
            "lines": list(lines) if known else []}


def head(text="Anxiety"):
    return line(text, 140, x0=200, x1=250)


def number(text, index=0):
    return line(text, 577, x0=100 if index % 2 == 0 else 343, x1=112 if index % 2 == 0 else 355, size=8)


def page(*blocks):
    return {"page_width": WIDTH, "page_height": HEIGHT, "geometry_known": True,
            "blocks": list(blocks)}


def run(pages, start=40, direction="ltr"):
    records = {str(start + offset): item for offset, item in enumerate(pages)}
    return body_paragraphs(records, range(start, start + len(pages)), direction)


def plain_pages(count, start=40, heads=None, numbers=None):
    """Pages with a head, two finished paragraphs and a printed page number."""
    return [page(
        block(head((heads or ["Anxiety"] * count)[i])),
        block(line(f"Opening {i} {FILL}", 158), line(f"and closing sentence {i}.", 172, x1=250)),
        block(line(f"Second {i} {FILL}", 300, x0=103), line("which also ends here.", 315, x1=250)),
        block(number((numbers or [str(start + n) for n in range(count)])[i], start + i)),
    ) for i in range(count)]


def test_misspelt_heads_and_numbers_are_removed_and_recorded():
    result = run(plain_pages(
        5, heads=["Anxiety", "Anaiety", "Angiety", "Anxiety", "Anciety"],
        numbers=["40", "41", "a2", "43", "44"]))
    text = "\n".join(result["paragraphs"])
    assert len(result["paragraphs"]) == len(result["confidences"]) == 10
    assert "iety" not in text and "a2" not in text and "43" not in text
    roles = [item["role"] for item in result["excluded"]]
    assert roles.count("page_header") == 5 and roles.count("page_number") == 5
    assert {item["sample"] for item in result["excluded"]} >= {"Anaiety", "a2", "43"}
    assert result["excluded"][0]["page_number"] == 41  # PDF page, counted from 1


def test_glued_head_is_cut_without_losing_the_body():
    pages = plain_pages(4)
    pages[2] = page(
        block(head("Angiety"), line(f"ing friendships {FILL}", 158), line("ends well.", 172, x1=200)),
        block(line("1 A note about a book.", 560, size=8, x1=250), number("42")))
    result = run(pages)
    assert f"ing friendships {FILL} ends well." in result["paragraphs"]
    assert "1 A note about a book." in result["paragraphs"]
    assert not any("iety" in text for text in result["paragraphs"])


def test_sentence_is_joined_across_head_number_and_footnote():
    pages = plain_pages(4)
    pages[1]["blocks"][2] = block(line(f"The care of an emi- {FILL}", 300, x0=103),
                                  line(f"{FILL} and of the emi-", 315))
    pages[1]["blocks"].insert(3, block(line("1 Cf. Mead, a small note set in small type.", 560, size=8)))
    pages[2]["blocks"][1] = block(line(f"nent doctor {FILL}", 158), line("was over.", 172, x1=200))
    paragraphs = run(pages)["paragraphs"]
    joined = next(i for i, text in enumerate(paragraphs) if "eminent doctor" in text)
    assert paragraphs[joined].endswith("was over.")
    assert paragraphs[joined + 1].startswith("1 Cf. Mead")


def test_capitalised_continuation_needs_a_page_break_and_no_indent():
    pages = plain_pages(4)
    pages[1]["blocks"][2] = block(line(f"Spirits {FILL}", 300, x0=103), line(f"{FILL} of the", 315))
    pages[2]["blocks"][1] = block(line(f"Renaissance {FILL}", 158), line("was over.", 172, x1=200))
    assert any("of the Renaissance" in text for text in run(pages)["paragraphs"])
    pages[2]["blocks"][1] = block(line(f"Renaissance {FILL}", 158, x0=103),
                                  line("was over.", 172, x1=200))
    assert not any("of the Renaissance" in text for text in run(pages)["paragraphs"])


def test_chapter_titles_and_short_headings_stay():
    pages = plain_pages(5)
    pages[2] = page(
        block(line("- CHAPTER 3 -", 180, x0=187, x1=280)),
        block(line("Anxiety", 203, x0=200, x1=250)),
        block(line(f"We use the term {FILL}", 264), line("quite freely.", 279, x1=200)),
        block(number("42")))
    paragraphs = run(pages)["paragraphs"]
    assert "- CHAPTER 3 -" in paragraphs and "Anxiety" in paragraphs


def test_numbers_that_belong_to_the_text_stay():
    pages = plain_pages(5)
    for index, value in enumerate(["1936", "512", "1938", "17", "1940"]):
        pages[index]["blocks"].insert(3, block(line(value, 500, x0=200, x1=220)))
    # The last row of a table with no page number below it.
    pages[4]["blocks"][-1] = block(line("1941", 577, x0=100, x1=120))
    paragraphs = run(pages)["paragraphs"]
    assert all(value in paragraphs for value in ("1936", "512", "1938", "17", "1940", "1941"))


def test_two_pages_are_not_enough_evidence():
    result = run(plain_pages(2))
    assert result["excluded"] == [] and "Anxiety" in result["paragraphs"]


def test_identical_pages_are_no_evidence_of_a_head():
    same = page(block(line("Only line", 140)), block(line("Another line", 300)))
    result = run([same] * 4)
    assert result["excluded"] == [] and result["paragraphs"].count("Only line") == 4


def test_unknown_geometry_is_never_touched():
    pages = [dict(page(block(line("Same words every time", 140), known=False),
                       block(line("41", 577), known=False)), geometry_known=False)
             for _ in range(5)]
    result = run(pages)
    assert result["excluded"] == [] and result["known_blocks"] == 0
    assert result["paragraphs"].count("Same words every time") == 5


@pytest.mark.parametrize(("direction", "first", "second"), [
    ("rtl", "هذا سطر كامل من المتن يستمر في", "الصفحة التالية من الكتاب"),
    ("ltr", "这一行正文一直写到右边并且没有结束", "下一页继续写完这句话"),
])
def test_scripts_without_letter_case_are_not_joined_by_guess(direction, first, second):
    pages = plain_pages(4)
    pages[1]["blocks"][2] = block(line(first, 300), line(first, 315))
    pages[2]["blocks"][1] = block(line(second, 158), line(second, 172))
    paragraphs = run(pages, direction=direction)["paragraphs"]
    assert not any(first in text and second in text for text in paragraphs)


def _opening(label, index):
    return page(block(line(label, 180, x0=187, x1=280)),
                block(line(f"Part {index} {FILL}", 264), line("quite freely.", 279, x1=200)),
                block(line("Every chapter opens on a page like this.", 400, x1=300)))


@pytest.mark.parametrize("labels", [
    [f"- CHAPTER {n} -" for n in range(1, 6)],
    ["Chapter One", "Chapter Two", "Chapter Three", "Chapter Four", "Chapter Five"],
    [f"Table {n}. Results" for n in range(1, 6)],
])
@pytest.mark.parametrize("between", [0, 1, 5])
def test_numbered_labels_are_never_running_heads(labels, between):
    pages = []
    for index, label in enumerate(labels):
        pages += [_opening(label, index), *plain_pages(between, start=40 + len(pages) + 1)]
    result = run(pages)
    assert all(label in result["paragraphs"] for label in labels)
    if between == 5:
        assert "Anxiety" not in result["paragraphs"]


def test_running_head_that_names_its_chapter_is_still_removed():
    assert "Chapter 3" not in run(plain_pages(6, heads=["Chapter 3"] * 6))["paragraphs"]


def _prose(index, opening=None):
    words = ["rivers", "merchants", "winter", "glass", "bakers", "letters", "horses"]
    first = opening or f"{words[index % 7]} {words[index // 7 % 7]} {words[(index * 3 + 1) % 7]} were mentioned"
    return page(block(line(first, 140, x1=250)),
                block(line(f"Body {index} {FILL}", 264),
                      line(f"{words[index % 7]} ended {words[index // 7 % 7]}.", 279 + index % 5 * 30, x1=200)))


def test_scattered_repeats_without_running_heads_stay():
    result = run([_prose(i, "HAMLET" if i % 6 == 0 else None) for i in range(30)])
    assert result["paragraphs"].count("HAMLET") == 5


def test_close_speaker_names_stay():
    result = run([_prose(i, "HAMLET." if i in (10, 11, 12) else None) for i in range(30)])
    assert result["paragraphs"].count("HAMLET.") == 3


def test_low_last_line_of_the_text_is_not_a_note():
    # One block per printed line, as Paddle returns them.
    pages = plain_pages(4)
    pages[1] = page(block(head()), block(line(f"They {FILL} and", 300)),
                    block(line("the boat that carried the winter mail across to", 314, size=8)),
                    block(number("41", 1)))
    pages[2]["blocks"][1] = block(line("island towns without news.", 158, x1=250))
    assert any("margin and the boat that carried the winter mail across to island towns" in text
               for text in run(pages)["paragraphs"])
    # A capital does not show that the line goes on, but it is no note either.
    pages[1]["blocks"][2] = block(line("London and the boat that carried the mail across to", 314, size=8))
    assert any("across to island towns" in text for text in run(pages)["paragraphs"])
