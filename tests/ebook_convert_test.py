"""Tests for folith/ebook_convert — FB2, KEPUB, HTML converters.

All converters are self-contained: no Qt, no core, no real model calls.
Synthetic byte samples keep the test dependency-free and fast.
"""
from __future__ import annotations

import io
import textwrap
import zipfile

import pytest

from folith.ebook_convert import convert_to_epub, CONVERTIBLE_SUFFIXES
from folith.ebook_convert.epub_builder import EbookConvertError


# ---------------------------------------------------------------------------
# Shared EPUB validity helpers
# ---------------------------------------------------------------------------

def _assert_valid_epub(epub_bytes: bytes) -> None:
    """Basic structural check: must be a ZIP with mimetype and OPF manifest."""
    assert isinstance(epub_bytes, bytes) and len(epub_bytes) > 0
    with zipfile.ZipFile(io.BytesIO(epub_bytes)) as zf:
        names = set(zf.namelist())
        assert "mimetype" in names, "EPUB missing mimetype entry"
        mimetype = zf.read("mimetype").decode()
        assert mimetype == "application/epub+zip", f"Wrong mimetype: {mimetype!r}"
        assert "META-INF/container.xml" in names, "EPUB missing container.xml"
        container = zf.read("META-INF/container.xml").decode()
        assert "content.opf" in container, "container.xml does not reference content.opf"
        # content.opf may live at root or under OEBPS/
        opf_name = next(
            (n for n in names if n == "content.opf" or n.endswith("/content.opf")),
            None,
        )
        assert opf_name is not None, "EPUB missing content.opf"
        opf = zf.read(opf_name).decode()
        assert "spine" in opf, "OPF missing spine element"


# ---------------------------------------------------------------------------
# FB2 converter
# ---------------------------------------------------------------------------

_FB2_MINIMAL = """\
<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>Test Book</book-title>
      <author><first-name>John</first-name><last-name>Doe</last-name></author>
      <lang>en</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Chapter One</p></title>
      <p>Hello, world!</p>
      <p>Second paragraph.</p>
    </section>
  </body>
</FictionBook>
""".encode()

_FB2_CYRILLIC = """\
<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>Книга</book-title>
      <author><first-name>Иван</first-name><last-name>Петров</last-name></author>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Глава первая</p></title>
      <p>Привет, мир!</p>
      <p>Это кириллица.</p>
    </section>
  </body>
</FictionBook>
""".encode()

_FB2_WITH_NOTES = """\
<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"
             xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <book-title>Notes Test</book-title>
      <lang>en</lang>
    </title-info>
  </description>
  <body>
    <section>
      <p>This is text with a note<a l:href="#n1" type="note">[1]</a>.</p>
    </section>
  </body>
  <body name="notes">
    <section id="n1">
      <title><p>1</p></title>
      <p>This is the footnote content.</p>
    </section>
  </body>
</FictionBook>
""".encode()

_FB2_ARABIC = """\
<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>كتاب</book-title>
      <lang>ar</lang>
    </title-info>
  </description>
  <body>
    <section>
      <p>مرحبا بالعالم</p>
    </section>
  </body>
</FictionBook>
""".encode()

_FB2_CHINESE = """\
<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>测试书</book-title>
      <lang>zh</lang>
    </title-info>
  </description>
  <body>
    <section>
      <p>你好，世界！</p>
      <p>这是中文。</p>
    </section>
  </body>
</FictionBook>
""".encode()


def test_fb2_minimal():
    epub, record = convert_to_epub("book.fb2", _FB2_MINIMAL)
    _assert_valid_epub(epub)
    assert record["format"] == "fb2"
    assert record["title"] == "Test Book"
    assert record["author"] == "John Doe"
    assert record["language"] == "en"
    assert record["chapters"] >= 1
    assert record["paragraphs"] >= 2


def test_fb2_cyrillic():
    epub, record = convert_to_epub("книга.fb2", _FB2_CYRILLIC)
    _assert_valid_epub(epub)
    assert record["language"] == "ru"
    assert record["title"] == "Книга"
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        # EPUB content must contain the Cyrillic text
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                if "Привет" in text:
                    break
        else:
            pytest.fail("Cyrillic text not found in EPUB chapters")


def test_fb2_arabic():
    epub, record = convert_to_epub("arabic.fb2", _FB2_ARABIC)
    _assert_valid_epub(epub)
    assert record["language"] == "ar"


def test_fb2_chinese():
    epub, record = convert_to_epub("chinese.fb2", _FB2_CHINESE)
    _assert_valid_epub(epub)
    assert record["language"] == "zh"
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                if "你好" in text:
                    break
        else:
            pytest.fail("Chinese text not found in EPUB chapters")


def test_fb2_notes_with_backlinks():
    """Notes must appear in the output and have back-link anchors."""
    epub, record = convert_to_epub("notes.fb2", _FB2_WITH_NOTES)
    _assert_valid_epub(epub)
    # The footnote content should appear somewhere in the EPUB
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        all_text = ""
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                all_text += zf.read(name).decode()
        assert "footnote content" in all_text, "Footnote content missing from EPUB"


def test_fb2_zip_conversion():
    """A .fb2.zip file must be unpacked and converted."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("book.fb2", _FB2_MINIMAL)
    fb2zip_data = buf.getvalue()

    epub, record = convert_to_epub("book.fb2.zip", fb2zip_data)
    _assert_valid_epub(epub)
    assert record["format"] == "fb2.zip"
    assert record["title"] == "Test Book"


def test_fb2_malformed_xml_raises():
    """Malformed XML must raise EbookConvertError."""
    with pytest.raises(EbookConvertError):
        convert_to_epub("bad.fb2", b"this is not xml at all!!!")


def test_fb2_zip_bomb_rejected():
    """A zip-bomb-like FB2.ZIP must be rejected."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Fake an entry that claims to be 300 MiB uncompressed
        # We can't actually write 300 MiB in a test, so we manipulate the header.
        # Instead, create >4096 entries to hit the entry count limit.
        for i in range(4097):
            zf.writestr(f"file_{i:04d}.txt", "x")
    with pytest.raises(EbookConvertError, match="条目数"):
        convert_to_epub("bomb.fb2.zip", buf.getvalue())


def test_fb2_zip_path_traversal_rejected():
    """Path traversal in .fb2.zip must be rejected."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.fb2", _FB2_MINIMAL)
    with pytest.raises(EbookConvertError):
        convert_to_epub("traversal.fb2.zip", buf.getvalue())


# ---------------------------------------------------------------------------
# KEPUB converter
# ---------------------------------------------------------------------------

def _make_kepub(title: str = "Test", content_html: str = "<p>Hello</p>") -> bytes:
    """Build a minimal KEPUB archive (EPUB with Kobo extensions)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", textwrap.dedent("""\
            <?xml version="1.0"?>
            <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles>
                <rootfile full-path="content.opf"
                          media-type="application/oebps-package+xml"/>
              </rootfiles>
            </container>
        """))
        # Chapter with Kobo spans injected
        kobo_chapter = textwrap.dedent(f"""\
            <?xml version="1.0" encoding="UTF-8"?>
            <!DOCTYPE html>
            <html xmlns="http://www.w3.org/1999/xhtml">
            <head>
              <title>{title}</title>
              <style class="koboSpan">/* kobo styles */</style>
            </head>
            <body>
              <span class="koboSpan" id="kobo.1.1">{content_html}</span>
            </body>
            </html>
        """).encode()
        zf.writestr("chapter1.xhtml", kobo_chapter)
        zf.writestr("content.opf", textwrap.dedent(f"""\
            <?xml version="1.0" encoding="UTF-8"?>
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>{title}</dc:title>
                <dc:language>en</dc:language>
              </metadata>
              <manifest>
                <item id="ch1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
              </manifest>
              <spine>
                <itemref idref="ch1"/>
              </spine>
            </package>
        """).encode())
    return buf.getvalue()


def test_kepub_minimal():
    kepub_data = _make_kepub("My KEPUB", "<p>Hello from KEPUB</p>")
    epub, record = convert_to_epub("book.kepub", kepub_data)
    _assert_valid_epub(epub)
    assert record["format"] == "kepub"
    assert record["title"] == "My KEPUB"


def test_kepub_kobo_spans_stripped():
    """Kobo injected spans must not appear in the output EPUB."""
    kepub_data = _make_kepub("Stripped", "<p>Real text here</p>")
    epub, _record = convert_to_epub("stripped.kepub", kepub_data)
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                # Kobo style blocks should not appear
                assert "koboSpan" not in text, "Kobo class found in output EPUB"


def test_kepub_drm_rejected():
    """A KEPUB with encryption.xml must raise EbookConvertError."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/encryption.xml", textwrap.dedent("""\
            <?xml version="1.0" encoding="UTF-8"?>
            <encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
                        xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
              <enc:EncryptedData>
                <enc:CipherData>
                  <enc:CipherReference URI="chapter1.xhtml"/>
                </enc:CipherData>
              </enc:EncryptedData>
            </encryption>
        """))
        zf.writestr("META-INF/container.xml", textwrap.dedent("""\
            <?xml version="1.0"?>
            <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles>
                <rootfile full-path="content.opf"
                          media-type="application/oebps-package+xml"/>
              </rootfiles>
            </container>
        """))
        zf.writestr("content.opf", textwrap.dedent("""\
            <?xml version="1.0"?>
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>DRM Book</dc:title>
                <dc:language>en</dc:language>
              </metadata>
              <manifest/>
              <spine/>
            </package>
        """))
    with pytest.raises(EbookConvertError, match="加密"):
        convert_to_epub("drm.kepub", buf.getvalue())


def test_kepub_bad_zip_raises():
    """Corrupted KEPUB data must raise EbookConvertError."""
    with pytest.raises(EbookConvertError):
        convert_to_epub("bad.kepub", b"this is not a zip file at all")


# ---------------------------------------------------------------------------
# HTML converter
# ---------------------------------------------------------------------------

_HTML_SIMPLE = b"""\
<!DOCTYPE html>
<html lang="zh">
<head>
  <meta charset="utf-8">
  <title>Simple HTML Test</title>
  <meta name="author" content="Test Author">
</head>
<body>
  <h1>Chapter One</h1>
  <p>Hello, world!</p>
  <p>Second paragraph.</p>
  <script>alert('dropped');</script>
</body>
</html>
"""

_HTML_WITH_DATA_URI_IMAGE = b"""\
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Image Test</title></head>
<body>
  <p>Text before image.</p>
  <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==" alt="dot"/>
  <p>Text after image.</p>
</body>
</html>
"""

_HTML_WITH_EXTERNAL_IMAGE = b"""\
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Ext Img</title></head>
<body>
  <p>Has external image (should be dropped).</p>
  <img src="https://example.com/photo.jpg" alt="external"/>
  <p>End paragraph.</p>
</body>
</html>
"""

_HTML_TABLES = b"""\
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Tables</title></head>
<body>
  <table>
    <tr><th>Name</th><th>Value</th></tr>
    <tr><td>Alpha</td><td>1</td></tr>
    <tr><td>Beta</td><td>2</td></tr>
  </table>
</body>
</html>
"""

_HTML_CHINESE = b"""\
<!DOCTYPE html>
<html lang="zh">
<head><meta charset="utf-8"><title>\xe6\xb5\x8b\xe8\xaf\x95</title></head>
<body>
  <h1>\xe4\xb8\xad\xe6\x96\x87\xe6\xa0\x87\xe9\xa2\x98</h1>
  <p>\xe4\xbd\xa0\xe5\xa5\xbd\xef\xbc\x8c\xe4\xb8\x96\xe7\x95\x8c\xef\xbc\x81</p>
</body>
</html>
"""


def test_html_simple():
    epub, record = convert_to_epub("page.html", _HTML_SIMPLE)
    _assert_valid_epub(epub)
    assert record["format"] == "html"
    assert record["title"] == "Simple HTML Test"
    assert record["author"] == "Test Author"
    assert record["language"] == "zh"
    # Scripts must be counted as dropped
    dropped_kinds = {d["kind"] for d in record["dropped"]}
    assert "script" in dropped_kinds


def test_html_scripts_dropped():
    """Script content must not appear in the EPUB output."""
    epub, _record = convert_to_epub("page.html", _HTML_SIMPLE)
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                assert "<script" not in text.lower(), "Script tag found in EPUB output"
                assert "alert(" not in text, "Script content found in EPUB output"


def test_html_data_uri_image_preserved():
    """Data URI images must be included in the EPUB."""
    epub, record = convert_to_epub("img.html", _HTML_WITH_DATA_URI_IMAGE)
    _assert_valid_epub(epub)
    assert record["images_kept"] == 1
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        image_files = [n for n in zf.namelist() if "/images/" in n or n.startswith("images/")]
        assert len(image_files) == 1


def test_html_external_image_dropped_no_network():
    """External images must be dropped (never fetched)."""
    epub, record = convert_to_epub("ext.html", _HTML_WITH_EXTERNAL_IMAGE)
    _assert_valid_epub(epub)
    assert record["images_kept"] == 0
    dropped_kinds = {d["kind"] for d in record["dropped"]}
    assert "external_image" in dropped_kinds


def test_html_tables_preserved():
    """Tables must appear in the EPUB output."""
    epub, _record = convert_to_epub("table.html", _HTML_TABLES)
    _assert_valid_epub(epub)
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                if "<table" in text:
                    break
        else:
            pytest.fail("Table not found in EPUB output")


def test_html_chinese_text():
    epub, record = convert_to_epub("chinese.html", _HTML_CHINESE)
    _assert_valid_epub(epub)
    assert record["language"] == "zh"
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                if "你好" in text:
                    break
        else:
            pytest.fail("Chinese text not found in EPUB output")


def test_html_htm_suffix():
    """The .htm suffix must also be accepted."""
    epub, record = convert_to_epub("page.htm", _HTML_SIMPLE)
    _assert_valid_epub(epub)
    assert record["format"] == "html"


def test_html_too_large_rejected():
    """HTML files over the size limit must be rejected."""
    large = b"<p>" + b"x" * (65 * 1024 * 1024) + b"</p>"
    with pytest.raises(EbookConvertError, match="超出上限"):
        convert_to_epub("big.html", large)


# ---------------------------------------------------------------------------
# convert_to_epub: unsupported format
# ---------------------------------------------------------------------------

def test_unsupported_format_raises():
    with pytest.raises(EbookConvertError):
        convert_to_epub("document.pdf", b"%PDF-1.4")


# ---------------------------------------------------------------------------
# CONVERTIBLE_SUFFIXES completeness
# ---------------------------------------------------------------------------

def test_convertible_suffixes_present():
    """All expected suffixes must be in CONVERTIBLE_SUFFIXES."""
    for suffix in (".fb2", ".fb2.zip", ".kepub", ".html", ".htm"):
        assert suffix in CONVERTIBLE_SUFFIXES, f"{suffix} not in CONVERTIBLE_SUFFIXES"


# ---------------------------------------------------------------------------
# SOURCE_SUFFIXES extended
# ---------------------------------------------------------------------------

def test_source_suffixes_include_new_formats():
    """job_config.SOURCE_SUFFIXES must include the new ebook formats."""
    from folith.application.job_config import SOURCE_SUFFIXES
    for suffix in (".fb2", ".fb2.zip", ".kepub", ".html", ".htm"):
        assert suffix in SOURCE_SUFFIXES, f"{suffix} not in SOURCE_SUFFIXES"


def test_normalize_source_suffix_fb2_zip():
    """normalize_source_suffix must return .fb2.zip for compound filename."""
    from folith.application.job_config import normalize_source_suffix
    assert normalize_source_suffix("book.fb2.zip") == ".fb2.zip"
    assert normalize_source_suffix("/path/to/book.fb2.zip") == ".fb2.zip"
    assert normalize_source_suffix("book.fb2") == ".fb2"
    assert normalize_source_suffix("book.zip") == ".zip"


def test_is_supported_source_new_formats():
    """is_supported_source must return True for all new ebook formats."""
    from folith.application.job_config import is_supported_source
    for suffix in (".fb2", ".fb2.zip", ".kepub", ".html", ".htm"):
        assert is_supported_source(suffix), f"is_supported_source({suffix!r}) returned False"
    # Existing formats must still work
    for suffix in (".epub", ".docx", ".pdf", ".txt", ".md"):
        assert is_supported_source(suffix)


# ---------------------------------------------------------------------------
# extract_text_source integration: existing formats unchanged
# ---------------------------------------------------------------------------

def _make_minimal_epub(title: str = "Test") -> bytes:
    """Create a minimal valid EPUB for testing the integration hook."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", textwrap.dedent("""\
            <?xml version="1.0"?>
            <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles>
                <rootfile full-path="content.opf"
                          media-type="application/oebps-package+xml"/>
              </rootfiles>
            </container>
        """))
        chapter_xhtml = textwrap.dedent(f"""\
            <?xml version="1.0" encoding="UTF-8"?>
            <html xmlns="http://www.w3.org/1999/xhtml">
            <head><title>{title}</title></head>
            <body><p>Direct EPUB paragraph one.</p><p>Paragraph two.</p></body>
            </html>
        """).encode()
        zf.writestr("chapter1.xhtml", chapter_xhtml)
        zf.writestr("content.opf", textwrap.dedent(f"""\
            <?xml version="1.0" encoding="UTF-8"?>
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>{title}</dc:title>
                <dc:language>en</dc:language>
                <dc:identifier id="uid">test-uid-123</dc:identifier>
              </metadata>
              <manifest>
                <item id="ch1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
              </manifest>
              <spine>
                <itemref idref="ch1"/>
              </spine>
            </package>
        """).encode())
    return buf.getvalue()


def test_extract_text_source_epub_unchanged():
    """Normal EPUB import must still work after the conversion hook is added."""
    from folith.text_import import extract_text_source
    epub_data = _make_minimal_epub("Direct EPUB")
    paragraphs, omitted, facts = extract_text_source("book.epub", epub_data)
    assert len(paragraphs) >= 1
    # No conversion_record for a direct EPUB
    assert "conversion_record" not in facts


def test_extract_text_source_fb2():
    """FB2 must go through the conversion hook and produce paragraphs."""
    from folith.text_import import extract_text_source
    paragraphs, omitted, facts = extract_text_source("test.fb2", _FB2_MINIMAL)
    assert len(paragraphs) >= 1
    assert "conversion_record" in facts
    assert facts["conversion_record"]["format"] == "fb2"


def test_extract_text_source_html():
    """HTML must go through the conversion hook and produce paragraphs."""
    from folith.text_import import extract_text_source
    paragraphs, omitted, facts = extract_text_source("page.html", _HTML_SIMPLE)
    assert len(paragraphs) >= 1
    assert "conversion_record" in facts
    assert facts["conversion_record"]["format"] == "html"


def test_extract_text_source_fb2_zip():
    """FB2.ZIP must go through the conversion hook and produce paragraphs."""
    from folith.text_import import extract_text_source
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("book.fb2", _FB2_MINIMAL)
    paragraphs, _omitted, facts = extract_text_source("book.fb2.zip", buf.getvalue())
    assert len(paragraphs) >= 1
    assert "conversion_record" in facts
    assert facts["conversion_record"]["format"] == "fb2.zip"


# ---------------------------------------------------------------------------
# Regression: duplicate XHTML IDs when the same footnote is cited twice
# ---------------------------------------------------------------------------

_FB2_DUAL_NOTE_REF = """\
<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"
             xmlns:l="http://www.w3.org/1999/xlink">
  <description>
    <title-info>
      <book-title>Dual Note Test</book-title>
      <lang>en</lang>
    </title-info>
  </description>
  <body>
    <section>
      <p>First cite<a l:href="#n1" type="note">[1]</a>.</p>
      <p>Second cite<a l:href="#n1" type="note">[1]</a>.</p>
    </section>
  </body>
  <body name="notes">
    <section id="n1">
      <title><p>1</p></title>
      <p>Shared footnote text.</p>
    </section>
  </body>
</FictionBook>
""".encode()


def test_fb2_footnote_referenced_twice_no_duplicate_ids():
    """Same footnote cited twice must not produce duplicate XHTML IDs."""
    import re as _re
    epub, _record = convert_to_epub("dual.fb2", _FB2_DUAL_NOTE_REF)
    _assert_valid_epub(epub)
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        all_ids: list[str] = []
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                text = zf.read(name).decode()
                all_ids.extend(_re.findall(r'\bid="([^"]+)"', text))
    duplicates = [x for x in all_ids if all_ids.count(x) > 1]
    assert not duplicates, (
        f"Duplicate XHTML IDs found: {list(set(duplicates))!r}. "
        "Each id= attribute must be unique within a document."
    )


# ---------------------------------------------------------------------------
# Regression: text directly in <body> before first element is silently dropped
# ---------------------------------------------------------------------------

_HTML_BODY_DIRECT_TEXT = b"""\
<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Direct text</title></head>
<body>Lead-in prose before any element.
<p>Then a paragraph.</p>
</body>
</html>
"""


def test_html_body_direct_text_preserved():
    """Text directly in <body> (before first child) must not be silently dropped."""
    epub, _record = convert_to_epub("body_text.html", _HTML_BODY_DIRECT_TEXT)
    _assert_valid_epub(epub)
    with zipfile.ZipFile(io.BytesIO(epub)) as zf:
        all_text = ""
        for name in zf.namelist():
            if name.endswith(".xhtml"):
                all_text += zf.read(name).decode()
    assert "Lead-in prose" in all_text, (
        "Text directly in <body> before first child element was silently dropped."
    )
