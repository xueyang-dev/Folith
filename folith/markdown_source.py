"""The one Markdown parser used to read a source file into paragraphs.

CommonMark has no footnotes.  It reads ``[^1]: Ibid.`` as a link definition
whenever the text after the colon is a single word, which silently removes the
note from the text.  That is the normal case for Chinese and Japanese notes
(no spaces) and for notes that only hold a URL.  Notes with spaces were always
kept as an ordinary paragraph, so every note is now treated that way.

The decision is taken inside the parser, not on the raw text: code blocks and
ordinary link definitions are never touched.
"""
from __future__ import annotations

from markdown_it import MarkdownIt
from markdown_it.rules_block import reference as _reference


def _reference_except_footnotes(state, start_line, end_line, silent) -> bool:
    start = state.bMarks[start_line] + state.tShift[start_line]
    if state.src.startswith("[^", start):
        return False
    return _reference(state, start_line, end_line, silent)


def markdown_parser(*, keep_footnotes: bool = True) -> MarkdownIt:
    """``keep_footnotes=False`` reads a file the way Folith did up to 0.9.0.1."""
    parser = MarkdownIt("commonmark").enable("table")
    if keep_footnotes:
        parser.block.ruler.at("reference", _reference_except_footnotes)
    return parser
