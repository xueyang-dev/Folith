"""#518: GitHub release bodies become short, safe plain-text highlights."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from folith.qt import update_notes  # noqa: E402

BODY = """## What's new

Some prose that is not the highlight list.

## Highlights

- **Faster review** for long documents
- Fixed `Crown` terminology links
- [Full details](https://example.invalid/notes) and ![shot](https://example.invalid/a.png)
- <b>Windows</b> installer restored<script>alert('x')</script>

## Fixes

- This section must not appear.
"""


def test_extracts_only_the_highlights_section_as_plain_text():
    text = update_notes.highlights(BODY)
    assert "Faster review" in text
    assert "Crown terminology links" in text
    assert "Windows installer restored" in text
    assert "Some prose" not in text, "text before the heading is not part of Highlights"
    assert "This section must not appear" not in text, "the next section must stop the extract"
    assert "**" not in text and "`" not in text
    assert "<b>" not in text and "<script>" not in text and "alert(" not in text
    assert "https://example.invalid/notes" not in text, "links keep their text, not the URL"
    assert "shot" in text, "an image keeps its alt text, never the URL"


def test_a_body_without_a_highlights_heading_still_yields_safe_text():
    text = update_notes.highlights("# Release\n\n- one\n- two")
    assert "one" in text and "two" in text
    assert text.startswith("Release")


def test_chinese_heading_is_recognised():
    text = update_notes.highlights("## 更新亮点\n\n- 审校更快\n\n## 修复\n\n- 不显示")
    assert "审校更快" in text
    assert "不显示" not in text


def test_length_is_capped_and_marked_as_truncated():
    text = update_notes.highlights("## Highlights\n\n" + "- " + "很长的亮点" * 500,
                                   max_chars=120)
    assert len(text) <= 121, text
    assert text.endswith("…")


def test_scripts_and_comments_never_survive():
    text = update_notes.sanitize(
        "<!-- hidden -->Hello <script>alert(1)</script><style>.x{}</style> world")
    assert text == "Hello  world" or text == "Hello world"
    assert "alert" not in text and "hidden" not in text
