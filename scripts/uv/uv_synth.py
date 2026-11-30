"""Deterministic synthetic data for the UV kit.

Only synthetic or public-domain-shaped text is used.  Nothing here reads the
operator's library, and every generator is seeded so both revisions see byte
identical input.
"""
from __future__ import annotations

import io
import zipfile
from typing import Iterable

#: English filler long enough to fill a four-segment batch (~90 chars each).
_PARAGRAPH_TEMPLATE = (
    "Sentence {index} of the measurement corpus describes a quiet riverbank "
    "scene with reeds, a distant boat, and a slow current."
)


def paragraphs(count: int, *, start: int = 1) -> list[str]:
    """Deterministic English paragraphs for the pipeline (UV2)."""
    return [_PARAGRAPH_TEMPLATE.format(index=index)
            for index in range(start, start + max(0, int(count)))]


def glossary(count: int, *, prefix: str = "UVTerm") -> list[dict]:
    """Locked glossary entries that do **not** occur in the corpus.

    A full scan is the cost being measured (#656): a term that never matches is
    still visited by the old per-entry × per-segment matcher.
    """
    return [
        {"source": f"{prefix}{index}", "target": f"术语{index}",
         "behavior": "translate", "status": "locked",
         "preferred": f"术语{index}"}
        for index in range(max(0, int(count)))
    ]


def literary_paragraphs() -> list[str]:
    """A synthetic literary chapter with dialogue, names and register shifts.

    Not a real book: the point is that UV3/UV6 see the same paragraphs on both
    revisions, with quotes and speaker turns the reviewers can compare.
    """
    return [
        "The rain had stopped by the time Mara reached the ferry landing, "
        "and the river carried the last of the storm toward the sea.",
        "\u201cYou are late,\u201d said Ivo, without turning around. "
        "\u201cThe boat has been waiting since noon.\u201d",
        "She set down her case and looked at the water. "
        "\u201cI walked,\u201d she said. \u201cThe road was worse than I remembered.\u201d",
        "A heron lifted from the reeds, slow and deliberate, as if it had "
        "all the time in the world.",
        "\u201cThere is no hurry now,\u201d Ivo said. \u201cThe tide turned an hour ago. "
        "We can cross in the morning.\u201d",
        "Mara did not answer at once. She was thinking of the letter in her "
        "coat, and of the name she had promised not to say aloud.",
        "The ferryman watched them from the shed, a thin man with a lamp "
        "that guttered whenever the wind found the door.",
        "\u201cTwo rooms,\u201d Ivo told him. \u201cAnd supper, if there is any.\u201d",
        "\u201cThere is bread,\u201d the ferryman said, \u201cand there is rain in the "
        "roof. You may choose which to complain about.\u201d",
        "They ate in silence. The lamp threw their shadows against the wall, "
        "and the river knocked softly at the pilings below.",
        "\u201cYou could still go back,\u201d Ivo said at last. \u201cNo one would blame you.\u201d",
        "\u201cI know,\u201d Mara said. She folded her hands on the table. "
        "\u201cThat is exactly why I cannot.\u201d",
        "Outside, the wind changed, and the reeds leaned together like "
        "conspirators.",
        "In the morning the water was flat and pale, and the far bank lay "
        "under a line of mist that would not lift until the sun was high.",
        "\u201cReady?\u201d the ferryman asked.",
        "Mara stepped into the boat. \u201cReady,\u201d she said, and the word "
        "sounded less certain than she had hoped.",
        "The crossing took longer than it looked from the shore. Halfway "
        "over, Ivo pointed at something in the water and laughed.",
        "\u201cA fish,\u201d he said. \u201cOnly a fish. You looked as if it were a sign.\u201d",
        "\u201cPerhaps it was,\u201d Mara said. \u201cI have learned to take what signs I am given.\u201d",
        "By the time they reached the far bank the mist had burned away, and "
        "the town stood above them, ordinary and real.",
        "The ferryman held the boat steady. \u201cMind the step,\u201d he said. "
        "\u201cIt is older than it looks.\u201d",
        "Mara climbed out, and did not look back at the water until she had "
        "reached the top of the stairs.",
        "Then she turned, and the river was only a river again, bright and "
        "indifferent, going where it had always gone.",
    ]


#: Chapter titles deliberately avoid a trailing number: ``_toc_links`` strips
#: trailing digits as page numbers, so "Chapter 1" would never match its heading.
CHAPTER_TITLES = (
    "The Ferry", "The Crossing", "The Landing", "The Inn", "The Letter",
    "The Market", "The Bell", "The Orchard", "The Storm", "The Cellar",
    "The Road", "The Bridge", "The Mill", "The Garden", "The Window",
    "The Harbour", "The Lighthouse", "The Field", "The Forest", "The Return",
    "The Wedding", "The Trial", "The Journey", "The Silence",
)


def chapter_title(number: int) -> str:
    if 1 <= number <= len(CHAPTER_TITLES):
        return CHAPTER_TITLES[number - 1]
    return f"Chapter {number}"


_XHTML = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{title}</title>
<link rel="stylesheet" href="book.css"/></head><body>{body}</body></html>"""


def _chapter_body(number: int, count: int, *, contents: bool) -> str:
    parts: list[str] = []
    if contents:
        parts.append("<p>Contents</p>")
        for index in range(1, count + 1):
            parts.append(f"<p>{chapter_title(index)}</p>")
    parts.append(f"<h1>{chapter_title(number)}</h1>")
    for index in range(1, count + 1):
        # The worker turns these into split target segments; the source itself
        # stays one paragraph so the export has to join the pieces.
        parts.append(
            f"<p>Paragraph {number}-{index}: \u201cThe river was quiet,\u201d "
            f"she said. \u201cWe should go on.\u201d</p>")
    return "".join(parts)


def build_epub(chapters: int = 20, paragraphs_per_chapter: int = 1000) -> bytes:
    """A valid EPUB 3 with a contents page, headings and 20k-ish paragraphs.

    One paragraph per block, so the extracted paragraph list is exactly the
    text this function wrote; the worker can build pairs by index without
    guessing.
    """
    chapters = max(1, int(chapters))
    per_chapter = max(1, int(paragraphs_per_chapter))
    files: dict[str, bytes] = {}
    manifest: list[str] = []
    spine: list[str] = []
    for number in range(1, chapters + 1):
        href = f"chapter-{number:04d}.xhtml"
        body = _chapter_body(number, per_chapter, contents=(number == 1))
        files[href] = _XHTML.format(title=chapter_title(number), body=body).encode("utf-8")
        manifest.append(
            f'<item id="text-{number}" href="{href}" '
            f'media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="text-{number}"/>')
    files["book.css"] = b"body { font-family: serif; } .hidden { display: none; }"
    manifest.append('<item id="css" href="book.css" media-type="text/css"/>')

    nav_items = "".join(
        f'<li><a href="chapter-{number:04d}.xhtml">{chapter_title(number)}</a></li>'
        for number in range(1, chapters + 1))
    files["nav.xhtml"] = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Contents</title>'
        '</head><body><nav epub:type="toc" id="toc"><h1>Contents</h1><ol>'
        + nav_items + "</ol></nav></body></html>").encode("utf-8")
    manifest.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')

    nav_points = "".join(
        f'<navPoint id="nav-{number}" playOrder="{number}">'
        f'<navLabel><text>{chapter_title(number)}</text></navLabel>'
        f'<content src="chapter-{number:04d}.xhtml"/></navPoint>'
        for number in range(1, chapters + 1))
    files["toc.ncx"] = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="uv-kit"/></head><docTitle>'
        '<text>UV synthetic book</text></docTitle><navMap>'
        + nav_points + "</navMap></ncx>").encode("utf-8")
    manifest.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')

    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
        'unique-identifier="id"><metadata '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="id">uv-kit-synthetic</dc:identifier>'
        '<dc:title>UV synthetic book</dc:title><dc:language>en</dc:language>'
        '</metadata><manifest>' + "".join(manifest) + '</manifest>'
        '<spine toc="ncx">' + "".join(spine) + '</spine></package>')
    files["content.opf"] = opf.encode("utf-8")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip",
                         compress_type=zipfile.ZIP_STORED)
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?>'
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
            'version="1.0"><rootfiles><rootfile full-path="EPUB/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>')
        for name, data in files.items():
            archive.writestr("EPUB/" + name, data)
    return buffer.getvalue()


#: Quote characters whose loss UV5 counts.
QUOTE_CHARS = "\u201c\u201d\u300c\u300d\u300e\u300f\"'"


def count_quotes(text: str) -> int:
    return sum(text.count(char) for char in QUOTE_CHARS)


def is_contents_entry(text: str) -> bool:
    return text.strip().lower() in {"contents", "table of contents", "目录", "目錄"}


def translate_heading(text: str) -> str:
    """'Chapter 12' -> '第 12 章'; other headings get a stable Chinese form."""
    stripped = text.strip()
    if stripped.lower().startswith("chapter "):
        number = stripped.split(None, 1)[1]
        return f"第 {number} 章"
    if stripped.lower() in {"contents", "table of contents"}:
        return "目录"
    return f"标题：{stripped}"


def translate_body_parts(index: int) -> list[str]:
    """Target segments for one body paragraph.

    The split shapes are the ones the 0.8.4 export got wrong (#630): a closing
    bracket or sentence-final mark followed by a lone ``"."`` or ``"”"``.
    """
    if index % 5 == 0:
        return [f"第 {index} 段正文发颤（完）", "."]
    if index % 7 == 0:
        return [f"他说：\u201c第 {index} 段走吧。", "\u201d"]
    if index % 11 == 0:
        return ["第一句。", "\u300c第二句\u300d", "."]
    return [f"第 {index} 段：\u201c河水很静，\u201d她说。\u201c我们该走了。\u201d"]


def join_expected(parts: Iterable[str]) -> str:
    """What a correct (0.8.5) join produces; used only for quote accounting."""
    return "".join(parts)
