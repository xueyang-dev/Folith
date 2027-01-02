"""Randomized destructive fuzz tests across all 7 tabular/KV formats (#1098).

Generates 200 small edge-case files per format (1,400 files total) from a fixed
random seed and runs each file through the full pipeline:
  open -> confirm mapping -> fake model (10% broken/missing var or empty) ->
  random human edits -> export (x2) -> reopen with independent parsers.

Acceptance invariants:
  - 0 broken variables in any exported deliverable
  - 0 formula / hidden-sheet / hidden-row / hidden-col / merged-cell / non-target mutations
  - untranslated_count matches actual untranslated non-locked units
  - double export produces byte-for-byte identical output
"""
from __future__ import annotations

import csv
import io
import json
import random
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import openpyxl
import pytest
import yaml
from openpyxl.styles import Font, PatternFill

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import fidelity  # noqa: E402
from folith.tabular import (  # noqa: E402
    batching as tab_batch,
    common,
    document,
    export as tab_export,
    pipeline as tab_pipe,
    po_file,
    protect,
    rpy_file,
)

FUZZ_SEED = 20261226
FILES_PER_FORMAT = 200
ALL_FORMATS = ("csv", "tsv", "json", "po", "rpy", "yaml", "xlsx")

_EDGE_FRAGMENTS_COMMON = (
    "Hello world",
    "Line one\nLine two",
    "First\r\nSecond",
    "  leading space",
    "trailing space  ",
    "  both sides  ",
    "\tindented text\t",
    'She said "hi"',
    "It's 'quoted'",
    'Mix "double" and \'single\'',
    "alpha, beta, gamma",
    "colA\tcolB",
    "مرحبا بالعالم",
    "שלום עולם",
    "RTL مرحبا + LTR text",
    "Launch 🚀🔥 now",
    "Family 👨‍👩‍👧‍👦 ready",
    "Wave 👋🏽 friend",
    "Backslash \\ path",
)

_EDGE_CONTROL_FRAGMENTS = (
    "Bell\x07alert",
    "Vertical\x0btab",
    "Form\x0cfeed",
    "Esc\x1bseq",
)

_GENERAL_PLACEHOLDERS = (
    "{0}",
    "{name}",
    "{{user}}",
    "%s",
    "%d",
    "%1$s",
    "%(count)d",
    "${item}",
    "<b>bold</b>",
    "<color=#ff0000>warn</color>",
)

_PO_PLACEHOLDERS = (
    "%s",
    "%d",
    "%(name)s",
    "%(count)d",
    "{0}",
    "{item}",
)

_RPY_PLACEHOLDERS = (
    "[player]",
    "[score!u]",
    "{b}hero{/b}",
    "{color=#ff0000}danger{/color}",
    "{w}",
)

_LOCKED_VALUES = (
    "12345",
    "99.50",
    "https://example.com/help",
    "{0}",
    "%s",
    "---",
)


def _pick_source_text(rng: random.Random, fmt: str, *, allow_c0: bool = True) -> str:
    """Build a realistic stress source string containing edge chars and variables."""
    pool = list(_EDGE_FRAGMENTS_COMMON)
    if allow_c0 and fmt in ("csv", "tsv", "json", "po", "rpy", "yaml"):
        pool.extend(_EDGE_CONTROL_FRAGMENTS)
    parts = [rng.choice(pool)]
    if rng.random() < 0.35:
        parts.append(rng.choice(pool))

    if fmt == "rpy":
        ph_pool = _RPY_PLACEHOLDERS
    elif fmt == "po":
        ph_pool = _PO_PLACEHOLDERS
    else:
        ph_pool = _GENERAL_PLACEHOLDERS

    n_ph = rng.choices([0, 1, 2], weights=[0.20, 0.55, 0.25])[0]
    for _ in range(n_ph):
        parts.append(rng.choice(ph_pool))

    text = " ".join(parts)
    if rng.random() < 0.18:
        ws = rng.choice(["  ", "\t", " \t "])
        if rng.random() < 0.5:
            text = ws + text
        else:
            text = text + ws
    return text


def _build_valid_translation(rng: random.Random, source: str, fmt: str, tag: str = "译") -> str:
    """Produce a valid translation preserving every protected token from *source*."""
    tokens = protect.extract(source, fmt)
    extras = [
        "确认",
        "多行\n说明",
        '含"引号"',
        "含'单引号'",
        "含,逗号",
        "مرحبا",
        "🚀",
        "key: value",
        "# hash",
    ]
    if fmt in ("csv", "tsv", "json", "po", "rpy", "yaml"):
        extras.extend(["bell\x07ok", "vt\x0bok"])
    # For YAML/JSON with no placeholders, occasionally return reserved YAML-like scalars
    if not tokens and fmt == "yaml" and rng.random() < 0.20:
        return rng.choice(["true", "null", "12345", "- item", "key: value", "# comment"])
    prefix = f"{tag}:{rng.choice(extras)}"
    if not tokens:
        return prefix
    token_str = " ".join(t.text for t in tokens)
    return f"{prefix} {token_str}"


def _corrupt_translation(rng: random.Random, source: str, fmt: str) -> str:
    """Inject one of the three required fault classes: broken var, missing var, or empty."""
    fault_kind = rng.choice(("broken", "missing", "empty"))
    if fault_kind == "empty":
        return rng.choice(["", "   ", "\t\n"])

    tokens = protect.extract(source, fmt)
    if fault_kind == "missing" and tokens:
        drop_idx = rng.randrange(len(tokens))
        kept = [t.text for i, t in enumerate(tokens) if i != drop_idx]
        return "漏变量 " + " ".join(kept)

    if fmt == "rpy":
        bad = rng.choice(["[broken_var", "{b}unclosed", "[extra_var]"])
    elif fmt == "po":
        bad = rng.choice(["%(broken", "%1$q", "{unexpected_var}"])
    else:
        bad = rng.choice(["${broken_var", "<b>unclosed", "{unexpected_var}", "%(bad"])
    valid = _build_valid_translation(rng, source, fmt, tag="坏")
    return f"{valid} {bad}"


def _csv_escape(value: str, delimiter: str) -> str:
    if any(ch in value for ch in (delimiter, '"', "\n", "\r")):
        return '"' + value.replace('"', '""') + '"'
    return value


def _encode_text_with_random_bom(rng: random.Random, text: str, *, allow_utf16: bool = True) -> bytes:
    roll = rng.random()
    if allow_utf16 and roll < 0.08:
        return b"\xff\xfe" + text.encode("utf-16-le")
    if allow_utf16 and roll < 0.12:
        return b"\xfe\xff" + text.encode("utf-16-be")
    if roll < 0.30:
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    return text.encode("utf-8")


def _gen_csv_or_tsv(rng: random.Random, case_idx: int, fmt: str) -> Tuple[str, bytes, Optional[Dict[str, Any]]]:
    delim = "\t" if fmt == "tsv" else ","
    ext = ".tsv" if fmt == "tsv" else ".csv"
    filename = f"fuzz_{case_idx}{ext}"
    nl = rng.choice(["\n", "\r\n"])

    # Cases 0..4: empty file; Cases 5..9: header-only file
    if case_idx < 5:
        raw = b"\xef\xbb\xbf" if case_idx % 2 == 1 else b""
        return filename, raw, None
    bilingual = rng.random() < 0.70
    headers = ["id", "source", "target", "note", "extra"] if bilingual else ["id", "source", "note"]
    if case_idx < 10:
        text = delim.join(headers) + (nl if case_idx % 2 == 0 else "")
        mapping = {
            "has_header": True,
            "columns": (
                {0: "id", 1: "source", 2: "target", 3: "comment", 4: "ignore"}
                if bilingual
                else {0: "id", 1: "source", 2: "comment"}
            ),
        }
        return filename, _encode_text_with_random_bom(rng, text), mapping

    use_ambiguous_hdr = rng.random() < 0.40
    hdr_row = [f"col_{i}" for i in range(len(headers))] if use_ambiguous_hdr else list(headers)

    n_rows = rng.randint(2, 10)
    lines = [delim.join(_csv_escape(h, delim) for h in hdr_row)]
    for r in range(n_rows):
        row_id = f"k_{case_idx}_{r}"
        if rng.random() < 0.15:
            src = rng.choice(_LOCKED_VALUES)
        elif rng.random() < 0.15:
            src = f"=SUM(A{r + 2}:A{r + 5}) total {{0}}"
        else:
            src = _pick_source_text(rng, fmt, allow_c0=True)
        note = rng.choice([
            "Main UI",
            "note, with, commas",
            'note "quoted"',
            "line1\nline2",
            "=FORMULA_NOTE(1+1)",
            "مرحبا 🚀",
        ])
        if bilingual:
            # Ragged row (missing trailing columns) in ~12% of rows
            if rng.random() < 0.12:
                cells = [row_id, src]
            else:
                if rng.random() < 0.25 and src not in _LOCKED_VALUES:
                    tgt = _build_valid_translation(rng, src, fmt, tag="已有")
                else:
                    tgt = ""
                extra = rng.choice(["100", "=A1+B1", "meta\tval", "keep_me"])
                cells = [row_id, src, tgt, note, extra]
        else:
            cells = [row_id, src, note]
        lines.append(delim.join(_csv_escape(c, delim) for c in cells))

    raw = _encode_text_with_random_bom(rng, nl.join(lines) + nl)
    mapping = {
        "has_header": True,
        "columns": (
            {0: "id", 1: "source", 2: "target", 3: "comment", 4: "ignore"}
            if bilingual
            else {0: "id", 1: "source", 2: "comment"}
        ),
    }
    return filename, raw, mapping


def _gen_json(rng: random.Random, case_idx: int) -> Tuple[str, bytes, Optional[Dict[str, Any]]]:
    filename = f"fuzz_{case_idx}.json"
    nl = rng.choice(["\n", "\r\n"])

    if case_idx < 5:
        return filename, _encode_text_with_random_bom(rng, "{}" + nl), None
    if case_idx < 10:
        return filename, _encode_text_with_random_bom(rng, "[]" + nl), None

    entries: List[str] = [
        f'  "version": {rng.randint(1, 99)}',
        f'  "enabled": {"true" if rng.random() < 0.5 else "false"}',
        '  "empty_val": null',
    ]

    if rng.random() < 0.50:
        s1 = _pick_source_text(rng, "json", allow_c0=True)
        s2 = _pick_source_text(rng, "json", allow_c0=True)
        entries.append(f'  "dup_key": {json.dumps(s1, ensure_ascii=False)}')
        entries.append(f'  "dup_key": {json.dumps(s2, ensure_ascii=False)}')

    n_top = rng.randint(1, 4)
    for i in range(n_top):
        val = rng.choice(_LOCKED_VALUES) if rng.random() < 0.20 else _pick_source_text(rng, "json", allow_c0=True)
        entries.append(f'  "msg_{i}": {json.dumps(val, ensure_ascii=False)}')

    nested_items = [
        f'      "deep_a": {json.dumps(_pick_source_text(rng, "json", allow_c0=True), ensure_ascii=False)}',
        f'      "deep_num": {rng.randint(0, 500)}',
        f'      "deep_b": {json.dumps(_pick_source_text(rng, "json", allow_c0=True), ensure_ascii=False)}',
    ]
    arr_items = [
        json.dumps(_pick_source_text(rng, "json", allow_c0=True), ensure_ascii=False),
        "42",
        json.dumps(_pick_source_text(rng, "json", allow_c0=True), ensure_ascii=False),
    ]
    entries.append('  "nested": {' + nl + ("," + nl).join(nested_items) + nl + "    }")
    entries.append('  "items": [' + ", ".join(arr_items) + "]")

    text = "{" + nl + ("," + nl).join(entries) + nl + "}" + nl
    return filename, _encode_text_with_random_bom(rng, text), None


def _yaml_quote_double(val: str) -> str:
    out: List[str] = ['"']
    for ch in val:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\x07":
            out.append("\\a")
        elif ch == "\x0b":
            out.append("\\v")
        elif ch == "\x0c":
            out.append("\\f")
        elif ch == "\x1b":
            out.append("\\e")
        elif ord(ch) < 0x20:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _gen_yaml(rng: random.Random, case_idx: int) -> Tuple[str, bytes, Optional[Dict[str, Any]]]:
    filename = f"fuzz_{case_idx}.yaml"
    nl = rng.choice(["\n", "\r\n"])
    if case_idx < 5:
        return filename, b"", None
    if case_idx < 10:
        return filename, f"# Only comments{nl}# Nothing translatable{nl}".encode("utf-8"), None

    lines = [
        f"# Header comment {case_idx}",
        "meta:",
        f"  version: {rng.randint(1, 10)}",
        "  active: true",
        "  empty: null",
        "ui:",
    ]

    if rng.random() < 0.45:
        s1 = _pick_source_text(rng, "yaml", allow_c0=True)
        s2 = _pick_source_text(rng, "yaml", allow_c0=True)
        lines.append(f"  dup_label: {_yaml_quote_double(s1)}")
        lines.append(f"  dup_label: {_yaml_quote_double(s2)}")

    n_keys = rng.randint(2, 5)
    for i in range(n_keys):
        if rng.random() < 0.15:
            val = rng.choice(_LOCKED_VALUES)
            lines.append(f"  locked_{i}: {_yaml_quote_double(val)}")
            continue
        style = rng.choice(("double", "single", "plain", "block"))
        if style == "plain":
            lines.append(f"  item_{i}: Simple button {{0}}")
        elif style == "single":
            lines.append(f"  item_{i}: 'It''s quoted {{name}}'")
        elif style == "block":
            lines.append(f"  item_{i}: |")
            lines.append("    First block line {0}")
            lines.append("    Second block line 🚀")
        else:
            val = _pick_source_text(rng, "yaml", allow_c0=True)
            lines.append(f"  item_{i}: {_yaml_quote_double(val)}")

    lines.append("  deep:")
    lines.append(f"    nested_msg: {_yaml_quote_double(_pick_source_text(rng, 'yaml', allow_c0=True))}")
    lines.append("    nested_num: 42")
    lines.append("  list_items:")
    lines.append(f"    - {_yaml_quote_double(_pick_source_text(rng, 'yaml', allow_c0=True))}")
    lines.append("    - 99")
    lines.append(f"    - {_yaml_quote_double(_pick_source_text(rng, 'yaml', allow_c0=True))}")

    raw = (nl.join(lines) + nl).encode("utf-8")
    return filename, raw, None


def _po_escape(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
    )


def _gen_po(rng: random.Random, case_idx: int) -> Tuple[str, bytes, Optional[Dict[str, Any]]]:
    filename = f"fuzz_{case_idx}.po"
    nl = rng.choice(["\n", "\r\n"])
    if case_idx < 5:
        return filename, b"", None

    nplurals = 3 if case_idx % 5 == 0 else 2
    blocks = [
        (
            'msgid ""' + nl
            + 'msgstr ""' + nl
            + '"Content-Type: text/plain; charset=UTF-8\\n"' + nl
            + f'"Plural-Forms: nplurals={nplurals}; plural=(n != 1);\\n"'
        )
    ]
    if case_idx < 10:
        return filename, (blocks[0] + nl).encode("utf-8"), None

    n_entries = rng.randint(2, 6)
    for i in range(n_entries):
        lines: List[str] = [f"#. Extracted comment {i}", f"#: src/app.py:{10 + i}"]
        if rng.random() < 0.30:
            lines.append(rng.choice(["#, fuzzy", "#, fuzzy, python-format"]))
        if rng.random() < 0.30:
            lines.append(f'msgctxt "ctx_{i}"')

        if rng.random() < 0.40:
            s_one = f"One item %d ({i}) " + rng.choice(["🚀", "مرحبا", 'with "quote"'])
            s_many = f"%d items ({i}) " + rng.choice(["Line1\nLine2", "  padded  ", "שלום"])
            lines.append(f'msgid "{_po_escape(s_one)}"')
            lines.append(f'msgid_plural "{_po_escape(s_many)}"')
            for pidx in range(nplurals):
                ref_src = s_one if pidx == 0 else s_many
                tval = _build_valid_translation(rng, ref_src, "po", tag=f"已有{pidx}") if rng.random() < 0.25 else ""
                lines.append(f'msgstr[{pidx}] "{_po_escape(tval)}"')
        else:
            src = rng.choice(_LOCKED_VALUES) if rng.random() < 0.15 else _pick_source_text(rng, "po", allow_c0=True)
            src_u = src if src in _LOCKED_VALUES else f"[{i}] {src}"
            if "\n" in src_u and rng.random() < 0.5:
                chunks = src_u.split("\n")
                lines.append('msgid ""')
                for ci, ch in enumerate(chunks):
                    suffix = "\n" if ci < len(chunks) - 1 else ""
                    lines.append(f'"{_po_escape(ch + suffix)}"')
            else:
                lines.append(f'msgid "{_po_escape(src_u)}"')
            tgt = (
                _build_valid_translation(rng, src_u, "po", tag="已有")
                if (rng.random() < 0.25 and src_u not in _LOCKED_VALUES)
                else ""
            )
            lines.append(f'msgstr "{_po_escape(tgt)}"')
        blocks.append(nl.join(lines))

    raw = (nl + nl).join(blocks).encode("utf-8") + nl.encode("utf-8")
    return filename, raw, None


def _rpy_escape(val: str, quote: str) -> str:
    esc = (
        val.replace("\\", "\\\\")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
    )
    if quote == '"':
        esc = esc.replace('"', '\\"')
    else:
        esc = esc.replace("'", "\\'")
    return f"{quote}{esc}{quote}"


def _gen_rpy(rng: random.Random, case_idx: int) -> Tuple[str, bytes, Optional[Dict[str, Any]]]:
    filename = f"fuzz_{case_idx}.rpy"
    nl = rng.choice(["\n", "\r\n"])
    if case_idx < 5:
        return filename, b"", None
    if case_idx < 10:
        return filename, f"# Ren'Py translation stub{nl}translate schinese strings:{nl}".encode("utf-8"), None

    lines = [
        f"# Generated script {case_idx}",
        "label untouched_scene:",
        "    scene bg room",
        '    $ score = 10 + 5',
        "",
    ]

    n_dlg = rng.randint(1, 3)
    for i in range(n_dlg):
        src = _pick_source_text(rng, "rpy", allow_c0=True)
        q = rng.choice(['"', "'"])
        speaker = rng.choice(["", "e ", "narrator "])
        mod = rng.choice(["", " with dissolve", " nointeract"])
        tgt = _build_valid_translation(rng, src, "rpy", tag="已有") if rng.random() < 0.25 else ""
        lines.append(f"translate schinese dlg_{case_idx}_{i}:")
        lines.append(f"    # {speaker}{_rpy_escape(src, q)}")
        lines.append(f"    {speaker}{_rpy_escape(tgt, q)}{mod}")
        lines.append("")

    lines.append("translate schinese strings:")
    n_str = rng.randint(1, 4)
    for i in range(n_str):
        src = rng.choice(_LOCKED_VALUES) if rng.random() < 0.15 else _pick_source_text(rng, "rpy", allow_c0=True)
        q = rng.choice(['"', "'"])
        tgt = (
            _build_valid_translation(rng, src, "rpy", tag="已有")
            if (rng.random() < 0.25 and src not in _LOCKED_VALUES)
            else ""
        )
        lines.append(f"    old {_rpy_escape(src, q)}")
        lines.append(f"    new {_rpy_escape(tgt, q)}")
        lines.append("")

    raw = (nl.join(lines) + nl).encode("utf-8")
    return filename, raw, None


def _gen_xlsx(rng: random.Random, case_idx: int) -> Tuple[str, bytes, Optional[Dict[str, Any]]]:
    filename = f"fuzz_{case_idx}.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "UI"

    # Cases 0..4: empty workbook (0 rows)
    if case_idx < 5:
        buf = io.BytesIO()
        wb.save(buf)
        mapping = {
            "format": "xlsx",
            "sheets": {"UI": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}}},
        }
        return filename, buf.getvalue(), mapping

    # Cases 5..9: header-only workbook + hidden sheet
    if case_idx < 10:
        ws.append(["id", "source", "target", "note", "formula"])
        ws_hid = wb.create_sheet("HiddenMeta")
        ws_hid.sheet_state = "hidden" if case_idx % 2 == 0 else "veryHidden"
        ws_hid.append(["meta_key", "meta_val"])
        ws_hid.append(["build", 42])
        buf = io.BytesIO()
        wb.save(buf)
        mapping = {
            "format": "xlsx",
            "sheets": {
                "UI": {
                    "has_header": True,
                    "columns": {0: "id", 1: "source", 2: "target", 3: "comment", 4: "ignore"},
                },
                "HiddenMeta": {"skip": True},
            },
        }
        return filename, buf.getvalue(), mapping

    use_ambiguous_hdr = rng.random() < 0.35
    hdr = ["c0", "c1", "c2", "c3", "c4", "c5"] if use_ambiguous_hdr else ["id", "source", "target", "note", "score", "calc"]
    ws.append(hdr)

    n_rows = rng.randint(3, 8)
    bold_font = Font(name="Calibri", bold=True, color="112233")
    fill_bg = PatternFill(start_color="FFEECC", end_color="FFEECC", fill_type="solid")

    for r_offset in range(n_rows):
        row_num = r_offset + 2
        row_id = f"x_{case_idx}_{r_offset}"
        if r_offset == 0 and rng.random() < 0.40:
            # Formula in source column
            src = f'=CONCAT("Item ", E{row_num})'
            tgt: Any = ""
        elif r_offset == 1 and rng.random() < 0.35:
            # Formula in target column (must be locked and never overwritten or crash export)
            src = _pick_source_text(rng, "xlsx", allow_c0=False)
            tgt = f'=IF(E{row_num}>0, "OK", "NO")'
        elif r_offset == 2 and rng.random() < 0.15:
            # Numeric value in target column (must be locked and never overwritten or crash export)
            src = _pick_source_text(rng, "xlsx", allow_c0=False)
            tgt = 999
        elif rng.random() < 0.15:
            src = rng.choice(_LOCKED_VALUES)
            tgt = ""
        else:
            src = _pick_source_text(rng, "xlsx", allow_c0=False)
            tgt = _build_valid_translation(rng, src, "xlsx", tag="已有") if rng.random() < 0.25 else ""

        note = rng.choice(["UI label", 'Note "q"', "Line1\nLine2", "مرحبا 🚀", "a, b"])
        score = (r_offset + 1) * 10
        calc = f"=SUM(E2:E{row_num})"
        ws.append([row_id, src, tgt, note, score, calc])

        if r_offset % 2 == 0:
            ws[f"B{row_num}"].font = bold_font
            ws[f"F{row_num}"].fill = fill_bg

    # Hidden rows (~50% of workbooks)
    if rng.random() < 0.50:
        hid_r = rng.randint(2, n_rows + 1)
        ws.row_dimensions[hid_r].hidden = True

    # Hidden columns (~50% of workbooks)
    if rng.random() < 0.50:
        ws.column_dimensions["E"].hidden = True
        ws.column_dimensions["F"].width = 24.5

    # Merged cells in non-target columns (~45%) and occasionally in target column (~10%)
    if n_rows >= 4:
        if rng.random() < 0.45:
            ws.merge_cells("D2:D3")
        if rng.random() < 0.10 and ws["C4"].value in ("", None) and ws["C5"].value in ("", None):
            ws.merge_cells("C4:C5")

    sheets_map: Dict[str, Any] = {
        "UI": {
            "has_header": True,
            "columns": {0: "id", 1: "source", 2: "target", 3: "comment", 4: "ignore", 5: "ignore"},
        }
    }
    if rng.random() < 0.75:
        hid_name = rng.choice(["HiddenData", "SecretSheet"])
        ws_h = wb.create_sheet(hid_name)
        ws_h.sheet_state = rng.choice(["hidden", "veryHidden"])
        ws_h.append(["key", "formula", "note"])
        ws_h.append(["total", "=SUM(1,2,3)", "DO NOT TOUCH"])
        ws_h.append(["flag", True, "مرحبا 🚀"])
        sheets_map[hid_name] = {"skip": True}

    buf = io.BytesIO()
    wb.save(buf)
    mapping = {"format": "xlsx", "sheets": sheets_map}
    return filename, buf.getvalue(), mapping


def _generate_case(fmt: str, case_idx: int) -> Tuple[random.Random, str, bytes, Optional[Dict[str, Any]]]:
    rng = random.Random(f"{FUZZ_SEED}:{fmt}:{case_idx}")
    if fmt in ("csv", "tsv"):
        fn, raw, mp = _gen_csv_or_tsv(rng, case_idx, fmt)
    elif fmt == "json":
        fn, raw, mp = _gen_json(rng, case_idx)
    elif fmt == "yaml":
        fn, raw, mp = _gen_yaml(rng, case_idx)
    elif fmt == "po":
        fn, raw, mp = _gen_po(rng, case_idx)
    elif fmt == "rpy":
        fn, raw, mp = _gen_rpy(rng, case_idx)
    elif fmt == "xlsx":
        fn, raw, mp = _gen_xlsx(rng, case_idx)
    else:
        raise ValueError(fmt)
    return rng, fn, raw, mp


def _read_csv_rows(data: bytes, delimiter: str) -> List[List[str]]:
    text, _enc, _bom = common.decode_strict(data)
    return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))


def _yaml_node_structure(node: Any) -> Any:
    """Convert a PyYAML AST node into a deterministic structure preserving duplicate keys."""
    if node is None:
        return None
    if isinstance(node, yaml.ScalarNode):
        return ("scalar", node.tag, node.value)
    if isinstance(node, yaml.SequenceNode):
        return ("seq", [_yaml_node_structure(c) for c in node.value])
    if isinstance(node, yaml.MappingNode):
        return (
            "map",
            [(_yaml_node_structure(k), _yaml_node_structure(v)) for k, v in node.value],
        )
    return ("other", repr(node))


def _assert_yaml_non_target_preserved(
    src_node: Any,
    out_node: Any,
    ctx: str,
) -> None:
    """Verify via PyYAML AST that keys, order, duplicate keys, and non-string scalars are untouched."""
    if src_node is None:
        assert out_node is None, f"{ctx}: empty yaml changed"
        return
    assert type(src_node) is type(out_node), f"{ctx}: node type changed {type(src_node)} -> {type(out_node)}"
    if isinstance(src_node, yaml.MappingNode):
        assert len(src_node.value) == len(out_node.value), f"{ctx}: mapping key count changed"
        for (sk, sv), (ok, ov) in zip(src_node.value, out_node.value):
            assert _yaml_node_structure(sk) == _yaml_node_structure(ok), f"{ctx}: YAML key changed"
            _assert_yaml_non_target_preserved(sv, ov, ctx)
    elif isinstance(src_node, yaml.SequenceNode):
        assert len(src_node.value) == len(out_node.value), f"{ctx}: sequence len changed"
        for sc, oc in zip(src_node.value, out_node.value):
            _assert_yaml_non_target_preserved(sc, oc, ctx)
    elif isinstance(src_node, yaml.ScalarNode):
        if src_node.tag != "tag:yaml.org,2002:str":
            assert out_node.tag == src_node.tag and out_node.value == src_node.value, (
                f"{ctx}: non-string YAML scalar mutated: {src_node} -> {out_node}"
            )


def _assert_json_non_target_preserved(src_val: Any, out_val: Any, ctx: str) -> None:
    """Compare JSON structures parsed with ``object_pairs_hook=list`` (preserving duplicate keys)."""
    if isinstance(src_val, list):
        assert isinstance(out_val, list) and len(src_val) == len(out_val), f"{ctx}: JSON container mismatch"
        if src_val and isinstance(src_val[0], tuple) and len(src_val[0]) == 2:
            for (sk, sv), (ok, ov) in zip(src_val, out_val):
                assert sk == ok, f"{ctx}: JSON key changed {sk!r} -> {ok!r}"
                _assert_json_non_target_preserved(sv, ov, ctx)
        else:
            for sv, ov in zip(src_val, out_val):
                _assert_json_non_target_preserved(sv, ov, ctx)
    elif not isinstance(src_val, str):
        assert type(src_val) is type(out_val) and src_val == out_val, (
            f"{ctx}: non-string JSON value mutated {src_val!r} -> {out_val!r}"
        )


def _assert_xlsx_independent_openpyxl(
    source_bytes: bytes,
    out_bytes: bytes,
    mapping: Mapping[str, Any],
    written_target_coords: Mapping[str, set],
    ctx: str,
) -> None:
    """Reopen both source and output XLSX with openpyxl and verify 0 formula/hidden/merge mutations."""
    wb_src = openpyxl.load_workbook(io.BytesIO(source_bytes), data_only=False)
    wb_out = openpyxl.load_workbook(io.BytesIO(out_bytes), data_only=False)

    assert wb_src.sheetnames == wb_out.sheetnames, f"{ctx}: sheetnames changed"

    sheets_cfg = mapping.get("sheets") or {}
    for sname in wb_src.sheetnames:
        ws_s = wb_src[sname]
        ws_o = wb_out[sname]
        assert ws_s.sheet_state == ws_o.sheet_state, f"{ctx}: sheet {sname!r} state mutated"

        is_skipped = bool((sheets_cfg.get(sname) or {}).get("skip")) or ws_s.sheet_state != "visible"
        if is_skipped:
            assert ws_s.max_row == ws_o.max_row and ws_s.max_column == ws_o.max_column, (
                f"{ctx}: hidden/skipped sheet {sname!r} dimensions mutated"
            )
            for r in range(1, ws_s.max_row + 1):
                for c in range(1, ws_s.max_column + 1):
                    assert ws_s.cell(r, c).value == ws_o.cell(r, c).value, (
                        f"{ctx}: hidden/skipped sheet {sname!r} cell ({r},{c}) mutated"
                    )
            continue

        for r_idx, dim in ws_s.row_dimensions.items():
            if dim.hidden:
                assert ws_o.row_dimensions[r_idx].hidden is True, (
                    f"{ctx}: hidden row {r_idx} in {sname!r} unhidden"
                )
        for col_letter, dim in ws_s.column_dimensions.items():
            if dim.hidden:
                assert ws_o.column_dimensions[col_letter].hidden is True, (
                    f"{ctx}: hidden col {col_letter} in {sname!r} unhidden"
                )
        src_merges = {str(rng_obj) for rng_obj in ws_s.merged_cells.ranges}
        out_merges = {str(rng_obj) for rng_obj in ws_o.merged_cells.ranges}
        assert src_merges == out_merges, f"{ctx}: merged cells mutated {src_merges} -> {out_merges}"

        allowed_coords = written_target_coords.get(sname, set())
        max_r = max(ws_s.max_row, ws_o.max_row)
        max_c = max(ws_s.max_column, ws_o.max_column)
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                coord = ws_s.cell(r, c).coordinate
                sv = ws_s.cell(r, c).value
                ov = ws_o.cell(r, c).value
                if isinstance(sv, str) and sv.startswith("="):
                    assert ov == sv, f"{ctx}: formula cell {sname}!{coord} mutated: {sv!r} -> {ov!r}"
                elif coord not in allowed_coords:
                    assert ov == sv, f"{ctx}: non-target cell {sname}!{coord} mutated: {sv!r} -> {ov!r}"

    with zipfile.ZipFile(io.BytesIO(source_bytes), "r") as zs, zipfile.ZipFile(io.BytesIO(out_bytes), "r") as zo:
        for name in zs.namelist():
            if name.startswith("xl/worksheets/sheet") and name != "xl/worksheets/sheet1.xml":
                assert zs.read(name) == zo.read(name), f"{ctx}: hidden/skipped ZIP part {name} changed"


def _run_full_flow_for_case(fmt: str, case_idx: int) -> None:
    ctx = f"[{fmt}#{case_idx}]"
    rng, filename, source_bytes, explicit_mapping = _generate_case(fmt, case_idx)

    # 1. Open (first pass without mapping to exercise detection / needs_mapping)
    _p0, _s0, facts0 = tab_pipe.extract_tabular_source(filename, source_bytes, mapping=None)
    assert facts0["tabular_format"] == fmt, ctx

    # 2. Confirm mapping (explicit mapping for csv/tsv/xlsx; direct for kv/po/rpy)
    if fmt in ("csv", "tsv", "xlsx") and explicit_mapping is not None:
        paras, _skipped, facts = tab_pipe.extract_tabular_source(
            filename, source_bytes, mapping=explicit_mapping
        )
    else:
        paras, _skipped, facts = _p0, _s0, facts0
    assert facts["tabular_mapping_confirmed"] is True, ctx

    tab_state = tab_pipe.build_tabular_state(facts)
    segments, seg_meta = tab_pipe.tabular_atomic_segmentation(paras)
    state = core.new_job_state(filename)
    state["paras"] = list(segments)
    state["source_paragraphs"] = list(paras)
    state["segmentation"] = seg_meta
    state["tabular"] = tab_state
    state["p1_done"] = True
    state["p2_done"] = True
    state["target_lang"] = "简体中文"
    state["delivery_config"]["deliver_original_tabular"] = True
    state["delivery_config"]["deliver_plain_docx"] = False
    state["delivery_config"]["deliver_bilingual_docx"] = False

    # 3. Fake model translation via real TabularBatchRuntime (10% fault probability)
    rt = tab_batch.prepare_runtime(state, f"fuzz-{fmt}-{case_idx}", lambda _jid: source_bytes)
    assert rt is not None, ctx
    unit_by_id = {u.unit_id: u for u in rt.units}

    batches = rt.make_batches(segments, batch_size=30, max_chars=4000, make_batches_fn=core.make_batches)
    all_pairs: List[Dict[str, Any]] = []
    offset = 0
    for bi, batch in enumerate(batches):
        batch_pairs: List[Optional[Dict[str, Any]]] = [None] * len(batch)
        blocked: set = set()
        for local_idx, para in enumerate(batch):
            rt.prefill_pair(local_idx, offset + local_idx, para, batch_pairs, blocked)

        to_translate = [(i, p) for i, p in enumerate(batch) if i not in blocked]
        if to_translate:
            targets: List[str] = []
            for _local_idx, src in to_translate:
                if rng.random() < 0.10:
                    targets.append(_corrupt_translation(rng, src, fmt))
                else:
                    targets.append(_build_valid_translation(rng, src, fmt))
            targets = rt.check_misalignment(
                bi,
                to_translate,
                targets,
                offset,
                retry_fn=lambda src_list=to_translate: [
                    _build_valid_translation(rng, s, fmt, tag="重试") for _i, s in src_list
                ],
            )
            for (local_idx, src), tgt in zip(to_translate, targets):
                batch_pairs[local_idx] = {
                    "source": src,
                    "target": tgt,
                    "initial_target": tgt,
                    "reviewed": False,
                    "review_status": "not_reviewed",
                    "from_tm": False,
                }

        batch_findings: List[Dict[str, Any]] = []
        rt.finalize_batch(bi, offset, batch, batch_pairs, batch_findings)
        for pair in batch_pairs:
            assert isinstance(pair, dict), ctx
            all_pairs.append(pair)
        offset += len(batch)

    state["pairs"] = all_pairs

    # 4. Random human edits (0..3 editable units: modify, clear, or break)
    editable_indices = [
        idx for idx, p in enumerate(state["pairs"])
        if not p.get("readonly") and not unit_by_id[p["external_segment"]["external_id"]].locked
    ]
    if editable_indices:
        k_edits = min(len(editable_indices), rng.randint(0, 3))
        for idx in rng.sample(editable_indices, k_edits):
            pair = state["pairs"][idx]
            uid = pair["external_segment"]["external_id"]
            src = unit_by_id[uid].source
            action = rng.choice(("edit_valid", "edit_clear", "edit_broken"))
            pair["human_edited"] = True
            pair["reviewed"] = True
            pair["review_status"] = "reviewed"
            if action == "edit_valid":
                pair["target"] = _build_valid_translation(rng, src, fmt, tag="人工")
            elif action == "edit_clear":
                pair["target"] = ""
            else:
                pair["target"] = _corrupt_translation(rng, src, fmt)

    # Identify pairs that must trigger blocking broken-placeholder rejection
    blocking_broken_indices: List[int] = []
    for idx, pair in enumerate(state["pairs"]):
        if pair.get("readonly"):
            continue
        uid = pair["external_segment"]["external_id"]
        unit = unit_by_id[uid]
        if unit.locked:
            continue
        tgt = str(pair.get("target") or "")
        if not tgt.strip():
            continue
        if tab_export.is_untouched_imported_existing(pair, unit=unit, retranslate_existing=False):
            continue
        if not protect.compare(unit.source, tgt, fmt)["ok"]:
            blocking_broken_indices.append(idx)

    # 5a. If any broken variable exists, export MUST refuse and emit ZERO deliverables
    if blocking_broken_indices:
        with pytest.raises(tab_export.TabularBrokenPlaceholderError) as exc_info:
            tab_export.export_tabular_bytes(state, source_bytes)
        flagged_idxs = {int(item["segment_index"]) for item in exc_info.value.broken_items}
        assert flagged_idxs == set(blocking_broken_indices), (
            f"{ctx}: broken placeholder mismatch flagged={flagged_idxs} expected={set(blocking_broken_indices)}"
        )
        bundle: Dict[str, bytes] = {}
        skipped_assets: Dict[str, str] = {}
        tab_export.append_delivery_assets(
            bundle, skipped_assets, state["delivery_config"], state, source_bytes
        )
        expected_asset = tab_export.tabular_asset_name(filename)
        assert expected_asset not in bundle, f"{ctx}: broken deliverable leaked into bundle"
        assert expected_asset in skipped_assets, f"{ctx}: refusal not recorded in skipped_assets"

        # Resolve flagged broken variables (fix or clear) so we also verify lossless export + reopen
        for idx in blocking_broken_indices:
            pair = state["pairs"][idx]
            uid = pair["external_segment"]["external_id"]
            pair["human_edited"] = True
            if rng.random() < 0.65:
                pair["target"] = _build_valid_translation(rng, unit_by_id[uid].source, fmt, tag="修正")
            else:
                pair["target"] = ""

    # 5b. Export twice -> byte-for-byte identical output
    out1, report1, asset1 = tab_export.export_tabular_bytes(state, source_bytes)
    out2, report2, asset2 = tab_export.export_tabular_bytes(state, source_bytes)
    assert asset1 == asset2, ctx
    assert out1 == out2, f"{ctx}: double export is NOT byte-for-byte deterministic"
    assert report1 == report2, f"{ctx}: double export report differs"

    # Compute exact expected untranslated count (non-locked, empty/whitespace target)
    expected_untranslated_ids: List[str] = []
    expected_written: Dict[str, str] = {}
    expected_actually_written: Dict[str, str] = {}
    is_doc_bilingual = bool(facts.get("tabular_bilingual"))
    for pair in state["pairs"]:
        if pair.get("readonly"):
            continue
        uid = pair["external_segment"]["external_id"]
        unit = unit_by_id[uid]
        if unit.locked:
            continue
        tgt = str(pair.get("target") or "")
        if not tgt.strip():
            expected_untranslated_ids.append(uid)
            continue
        expected_written[uid] = tgt
        unit_bilingual = bool(unit.meta.get("bilingual", is_doc_bilingual))
        has_existing = unit_bilingual and bool(unit.target.strip())
        if not (has_existing and tgt == unit.target and not pair.get("human_edited")):
            expected_actually_written[uid] = tgt

    assert report1["untranslated_count"] == len(expected_untranslated_ids), (
        f"{ctx}: untranslated_count {report1['untranslated_count']} != expected {len(expected_untranslated_ids)}"
    )
    assert report1["untranslated_unit_ids"] == expected_untranslated_ids[:20], ctx

    # 6. Reopen exported deliverable via document layer -> 0 broken variables
    reopened = document.open_document(
        filename,
        out1,
        mapping=state["tabular"]["mapping"] if fmt in ("csv", "tsv", "xlsx") else None,
    )
    assert not reopened["needs_mapping"], ctx
    out_units = reopened["units"]
    assert [u.unit_id for u in out_units] == [u.unit_id for u in rt.units], f"{ctx}: unit_id order drifted"

    is_bilingual = bool(reopened["bilingual"])
    for orig_u, out_u in zip(rt.units, out_units):
        if orig_u.locked:
            assert out_u.source == orig_u.source, f"{ctx}: locked unit {orig_u.unit_id} source mutated"
            assert out_u.target == orig_u.target, f"{ctx}: locked unit {orig_u.unit_id} target mutated"
            continue
        if orig_u.unit_id in expected_written:
            out_text = out_u.target if is_bilingual else out_u.source
            cmp_res = protect.compare(orig_u.source, out_text, fmt)
            assert cmp_res["ok"], (
                f"{ctx}: BROKEN VARIABLE in exported output for {orig_u.unit_id}: "
                f"src={orig_u.source!r} out={out_text!r} diff={cmp_res}"
            )
        else:
            assert out_u.source == orig_u.source, f"{ctx}: untranslated unit {orig_u.unit_id} source mutated"
            if is_bilingual:
                assert out_u.target == orig_u.target, f"{ctx}: untranslated unit {orig_u.unit_id} target mutated"

    # 7. Independent format-specific parser verification
    if fmt == "xlsx":
        written_coords: Dict[str, set] = {}
        for uid in expected_written:
            u = unit_by_id[uid]
            s_name = str(u.meta["sheet"])
            t_ref = str(u.meta["target_cell"])
            written_coords.setdefault(s_name, set()).add(t_ref)
        _assert_xlsx_independent_openpyxl(
            source_bytes, out1, state["tabular"]["mapping"], written_coords, ctx
        )
    elif fmt == "json":
        src_text, _, _ = common.decode_strict(source_bytes)
        out_text_s, _, _ = common.decode_strict(out1)
        src_parsed = json.loads(src_text, object_pairs_hook=list)
        out_parsed = json.loads(out_text_s, object_pairs_hook=list)
        _assert_json_non_target_preserved(src_parsed, out_parsed, ctx)
    elif fmt == "yaml":
        src_text, _, _ = common.decode_strict(source_bytes)
        out_text_s, _, _ = common.decode_strict(out1)
        yaml.safe_load(out_text_s)
        src_ast = yaml.compose(src_text)
        out_ast = yaml.compose(out_text_s)
        _assert_yaml_non_target_preserved(src_ast, out_ast, ctx)
    elif fmt in ("csv", "tsv"):
        delim = "\t" if fmt == "tsv" else ","
        src_rows = _read_csv_rows(source_bytes, delim)
        out_rows = _read_csv_rows(out1, delim)
        assert len(src_rows) == len(out_rows), f"{ctx}: CSV/TSV row count changed"
        written_cells = {
            (int(unit_by_id[uid].meta["row"]), int(unit_by_id[uid].meta["target_col"]))
            for uid in expected_written
        }
        for r_idx, (sr, orow) in enumerate(zip(src_rows, out_rows)):
            # Ragged rows may gain padded empty cells up to target_col when translated
            for c_idx, sv in enumerate(sr):
                if (r_idx, c_idx) not in written_cells:
                    assert c_idx < len(orow) and sv == orow[c_idx], (
                        f"{ctx}: non-target CSV/TSV cell ({r_idx},{c_idx}) mutated: {sv!r} -> {orow[c_idx]!r}"
                    )
    elif fmt == "po":
        src_entries = po_file.read(source_bytes)
        out_entries = po_file.read(out1)
        assert len(src_entries) == len(out_entries), f"{ctx}: PO entry count changed"
        for se, oe in zip(src_entries, out_entries):
            assert se.entry_id == oe.entry_id, ctx
            assert se.source == oe.source, f"{ctx}: PO msgid mutated for {se.entry_id}"
            assert se.meta.get("msgctxt") == oe.meta.get("msgctxt"), f"{ctx}: PO msgctxt mutated for {se.entry_id}"
            assert se.comment == oe.comment, f"{ctx}: PO comment mutated for {se.entry_id}"
    elif fmt == "rpy":
        src_entries = rpy_file.read(source_bytes)
        out_entries = rpy_file.read(out1)
        assert len(src_entries) == len(out_entries), f"{ctx}: RPY entry count changed"
        for se, oe in zip(src_entries, out_entries):
            assert se.entry_id == oe.entry_id, ctx
            assert se.source == oe.source, f"{ctx}: RPY source/old mutated for {se.entry_id}"
        if b"label untouched_scene:" in source_bytes:
            assert b"label untouched_scene:" in out1, f"{ctx}: non-target RPY label removed"
            assert b"scene bg room" in out1, f"{ctx}: non-target RPY scene mutated"
            assert b"$ score = 10 + 5" in out1, f"{ctx}: non-target RPY python line mutated"

    # 8. Delivery fidelity check confirms 0 non-target / skipped-sheet mutations
    if rt.units:
        fid = fidelity.inspect_delivery_fidelity(
            state,
            source_bytes,
            out1,
            source_filename=filename,
            exported_filename=asset1,
        )
        assert fid["checked"] is True, ctx
        assert fid["tabular"]["non_target_mismatch_count"] == 0, f"{ctx}: fidelity non-target mismatch: {fid}"
        assert fid["tabular"]["skipped_sheets_mismatch_count"] == 0, f"{ctx}: fidelity skipped-sheet mismatch: {fid}"
        assert fid["tabular"]["unit_order_match"] is True, f"{ctx}: fidelity unit order mismatch: {fid}"
        if expected_untranslated_ids:
            expected_status = "untranslated" if expected_actually_written else "missing_translation"
            assert fid["ok"] is False and fid["status"] == expected_status, (
                f"{ctx}: partial job fidelity mismatch: {fid}"
            )
        elif expected_actually_written:
            assert fid["ok"] is True, f"{ctx}: complete job fidelity failed: {fid}"


@pytest.mark.parametrize("fmt", ALL_FORMATS)
def test_tabular_fuzz_200_files_per_format(fmt: str) -> None:
    """Run all 200 randomized edge-case files for *fmt* without early abort."""
    t0 = time.monotonic()
    failures: List[str] = []
    for case_idx in range(FILES_PER_FORMAT):
        try:
            _run_full_flow_for_case(fmt, case_idx)
        except Exception as exc:  # noqa: BLE001 - collect all failures across 200 cases
            failures.append(f"{fmt}#{case_idx}: {type(exc).__name__}: {exc}")
    elapsed = time.monotonic() - t0
    assert elapsed < 45.0, f"{fmt} fuzz suite took too long: {elapsed:.2f}s"
    assert not failures, (
        f"{fmt}: {len(failures)}/{FILES_PER_FORMAT} fuzz cases failed "
        f"(first 10):\n  " + "\n  ".join(failures[:10])
    )


def test_xlsx_hidden_empty_target_column_must_be_locked() -> None:
    """A hidden target column whose cells are all empty must still lock its units."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Strings"
    ws.append(["id", "source", ""])
    ws.append(["k1", "Hello {0}", ""])
    ws.column_dimensions["C"].hidden = True
    buf = io.BytesIO()
    wb.save(buf)
    raw = buf.getvalue()
    mapping = {
        "format": "xlsx",
        "sheets": {"Strings": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}}},
    }
    opened = document.open_document("hidden_target_col.xlsx", raw, mapping=mapping)
    assert len(opened["units"]) == 1
    assert opened["units"][0].locked is True
    assert opened["units"][0].lock_reason == "hidden_column"
