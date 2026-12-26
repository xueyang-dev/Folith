"""Markdown footnotes without spaces must reach the translation (#1097).

CommonMark reads ``[^1]: Ibid.`` as a link definition, so Chinese notes, one-word
notes and bare URLs used to vanish on import without a word.
"""
import html
import io
import zipfile

import pytest

import core
from folith.application import workspace
from folith.epub import EpubExportError, build_bilingual_epub, build_translation_epub
from folith.outline_anchor import match_paragraph_positions
from folith.source_outline import parse_source_outline
from folith.source_update import Classification, Resolution
from folith.text_import import extract_text_source


def paragraphs_of(text, **options):
    return extract_text_source("a.md", text.encode("utf-8"), **options)[0]


@pytest.mark.parametrize("note", [
    "这是中文脚注。", "Ibid.", "https://example.com/a", "<https://example.com/a>",
    "/relative 'title'", "脚注内容（1987年版）"])
@pytest.mark.parametrize("label", ["1", "注", "note-a"])
def test_a_note_without_spaces_is_kept_and_its_mark_is_unchanged(note, label):
    result = paragraphs_of(f"正文[^{label}]，后文。\n\n[^{label}]: {note}\n\n末段。\n")
    shown = note.strip("<>")
    assert result == [f"正文[^{label}]，后文。", f"[^{label}]: {shown}", "末段。"]


def test_every_note_in_a_run_and_its_continuation_is_kept():
    text = "甲[^1]乙[^2]丙[^3]。\n\n[^1]: 甲注。\n[^2]: Ibid.\n[^3]: 第一行\n    续行\n"
    joined = "\n".join(paragraphs_of(text))
    for part in ("甲[^1]乙[^2]丙[^3]。", "[^1]: 甲注。", "[^2]: Ibid.", "[^3]: 第一行", "续行"):
        assert part in joined


@pytest.mark.parametrize("text", [
    "正文[^1]。\r\n\r\n[^1]: 中文脚注。\r\n", "正文[^1]。\n\n[^1]: 中文脚注。",
    "正文[^1]。\n\n   [^1]: 中文脚注。\n", "正文[^1]。\n\n> [^1]: 中文脚注。\n",
    "正文[^1]。\n\n- [^1]: 中文脚注。\n"])
def test_line_endings_indentation_and_containers(text):
    assert paragraphs_of(text) == ["正文[^1]。", "[^1]: 中文脚注。"]


@pytest.mark.parametrize("text", [
    "Body[^1] more.\n\n[^1]: An English note here.\n\nLast.\n",
    "Body[^1] and [^2].\n\n[^1]: An English note.\n[^2]: Another English note.\n",
    "See [a] and [b][a].\n\n[a]: https://example.com\n",
    "See [a].\n\n[a]: https://example.com 'Title here'\n\nLast.\n",
    "# T\n\n- one\n- two\n\n| A | B |\n|---|---|\n| C | D |\n",
    "Text.\n\n    [^1]: 缩进代码\n\nEnd.\n", "Text.\n\n```\n[^1]: 围栏代码\n```\n\nEnd.\n",
    "Inline `[^1]: 行内代码` stays.\n"])
def test_sources_that_already_worked_read_exactly_as_before(text):
    data = text.encode("utf-8")
    assert extract_text_source("a.md", data) == extract_text_source(
        "a.md", data, keep_footnotes=False)


def test_code_blocks_are_carried_verbatim():
    _p, _u, facts = extract_text_source(
        "a.md", "正文。\n\n```\n[^1]: 围栏代码\n```\n".encode())
    assert [block["text"] for block in facts["verbatim_blocks"]] == ["[^1]: 围栏代码"]


SOURCE = "# 第一章\n\n正文[^1]。\n\n[^1]: 中文脚注。\n\n# 第二章\n\n后文。\n"


def test_import_report_and_outline_read_the_same_paragraphs():
    paragraphs, _warnings, _report = core.extract_document_paragraphs_with_report(
        "a.md", SOURCE.encode())
    outline = parse_source_outline("a.md", SOURCE.encode())
    assert outline["paragraphs"] == paragraphs == [
        "第一章", "正文[^1]。", "[^1]: 中文脚注。", "第二章", "后文。"]
    assert [node["para_start"] for node in outline["nodes"]] == [0, 3]


def _task(paragraphs, *, recorded=True):
    state = {"filename": "a.md", "source_lang": "简体中文", "target_lang": "English",
             "source_paragraphs": list(paragraphs), "paras": list(paragraphs),
             "pairs": [{"source": text, "target": f"T{index}"}
                       for index, text in enumerate(paragraphs)]}
    if recorded:
        state["source_paras"] = list(paragraphs)
    return state


def _body(data):
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return html.unescape("".join(
            book.read(name).decode("utf-8") for name in book.namelist()
            if name.endswith(".xhtml") and "nav" not in name))


@pytest.mark.parametrize("build", [build_translation_epub, build_bilingual_epub])
@pytest.mark.parametrize("recorded", [True, False])
def test_a_task_imported_before_the_fix_still_exports_in_place(build, recorded):
    before = paragraphs_of(SOURCE, keep_footnotes=False)
    assert before == ["第一章", "正文^1。", "第二章", "后文。"]
    body = _body(build(_task(before, recorded=recorded), SOURCE.encode())[0])
    places = [body.index(f"T{index}<") for index in range(4)]
    assert places == sorted(places)


def test_a_new_task_exports_the_note_and_a_foreign_source_is_still_refused():
    state = _task(paragraphs_of(SOURCE))
    body = _body(build_translation_epub(state, SOURCE.encode())[0])
    assert [f"T{index}" in body for index in range(5)] == [True] * 5
    with pytest.raises(EpubExportError):
        build_translation_epub(state, (SOURCE + "\n多出一段。\n").encode())


def test_chapters_of_an_older_task_do_not_shift():
    before = paragraphs_of(SOURCE, keep_footnotes=False)
    outline = parse_source_outline("a.md", SOURCE.encode())
    positions = match_paragraph_positions(outline["paragraphs"], before)
    assert {outline["paragraphs"][new]: before[old] for new, old in positions.items()} == {
        "第一章": "第一章", "第二章": "第二章", "后文。": "后文。"}


def test_updating_an_older_task_with_the_same_file_adds_the_note(tmp_path, monkeypatch):
    """The release notes send people here: importing the file again returns the old task."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    before = paragraphs_of(SOURCE, keep_footnotes=False)
    state = core.new_job_state("a.md")
    state.update(_task(before), p1_done=True, p2_done=True)
    core.save_source("old", SOURCE.encode())
    core.save_job_state("old", state)
    again = tmp_path / "a.md"
    again.write_bytes(SOURCE.encode())

    payload = workspace.prepare_source_update("old", str(again))
    for entry in payload["plan"].entries:
        if entry.classification == Classification.SUSPECTED_CHANGED and not entry.resolution:
            payload["plan"].resolve(entry.entry_id, Resolution.CONFIRM_REUSE)
    workspace.execute_source_update("old", payload)

    updated = core.load_job_state("old")
    pairs = updated["pairs"]
    assert [pair["source"] for pair in pairs] == paragraphs_of(SOURCE)
    assert [pair["target"] for pair in pairs if pair["source"] in before] == ["T0", "T2", "T3"]
    assert pairs[2]["target"] == "" and pairs[2]["retranslation_required"]
    pairs[1]["target"], pairs[2]["target"] = "TEXT", "NOTE"
    body = _body(build_translation_epub(updated, SOURCE.encode())[0])
    assert all(target in body for target in ("T0", "TEXT", "NOTE", "T2", "T3"))
