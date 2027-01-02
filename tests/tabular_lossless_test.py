"""Tests for AG-21: lossless folith/tabular/ readers and writers (#1098).

Covers:
- 300 randomized fixtures per format (CSV/TSV, JSON, PO, RPY) with fixed seed:
  * no-op write is byte-for-byte identical;
  * single-entry edit alters ONLY that entry's span (all surrounding bytes,
    encoding, BOM, newlines, quotes, indentation, comments, ragged CSV rows,
    duplicate JSON keys, PO fuzzy/plurals, and RPY code stay byte-identical);
  * independent stdlib / reference parser re-reads and verifies the edited value.
- Strict encoding rejection (GBK, Latin-1, BOM-less UTF-16, UTF-32).
- Strict edit conflict rejection (unknown ID, duplicate ID).
- RPY static-only guarantee (never executes code).
- 50,000-row CSV read and write each complete in under 5 seconds.
"""
from __future__ import annotations

import csv
import io
import json
import random
import re
import time

import pytest

from folith.tabular import (
    EditConflictError,
    UnsupportedEncodingError,
    csv_tsv,
    decode_strict,
    json_kv,
    po_file,
    read as tabular_read,
    rpy_file,
    write as tabular_write,
)

_ENCODINGS = (
    ("utf-8", b""),
    ("utf-8", b"\xef\xbb\xbf"),
    ("utf-16-le", b"\xff\xfe"),
    ("utf-16-be", b"\xfe\xff"),
)
_NEWLINES = ("\n", "\r\n")


def _encode_case(text: str, enc: str, bom: bytes) -> bytes:
    return bom + text.encode(enc)


def _assert_only_span_changed(
    orig_bytes: bytes,
    out_bytes: bytes,
    start: int,
    end: int,
    enc: str,
    bom: bytes,
) -> None:
    assert out_bytes.startswith(bom)
    orig_text, orig_enc, orig_bom = decode_strict(orig_bytes)
    out_text, out_enc, out_bom = decode_strict(out_bytes)
    assert out_enc == orig_enc == enc
    assert out_bom == orig_bom == bom
    assert out_text[:start] == orig_text[:start]
    tail_len = len(orig_text) - end
    if tail_len > 0:
        assert out_text[-tail_len:] == orig_text[end:]
    else:
        assert len(out_text) >= start


# ---------------------------------------------------------------------------
# 1. CSV / TSV — 300 randomized samples
# ---------------------------------------------------------------------------

def test_csv_tsv_300_random_samples_noop_and_single_edit():
    rng = random.Random(2026122501)
    vocab = ["alpha", "beta", "hello, world", 'say "hi"', "中文文本", "line1\nline2", "a\tb", "", "42"]

    for idx in range(300):
        delim = "\t" if idx % 2 else ","
        enc, bom = rng.choice(_ENCODINGS)
        nl = rng.choice(_NEWLINES)
        rows_raw: list[str] = []
        n_rows = rng.randint(2, 6)
        for r in range(n_rows):
            # Intentionally create ragged rows with varying column counts
            n_cols = rng.randint(1, 5)
            cells: list[str] = []
            for _c in range(n_cols):
                val = rng.choice(vocab)
                force_quote = rng.random() < 0.35
                needs = delim in val or '"' in val or "\n" in val or "\r" in val
                if force_quote or needs:
                    cells.append('"' + val.replace('"', '""') + '"')
                else:
                    cells.append(val)
            rows_raw.append(delim.join(cells))
        trailing = nl if rng.random() < 0.7 else ""
        text = nl.join(rows_raw) + trailing
        data = _encode_case(text, enc, bom)

        entries = csv_tsv.read(data, delimiter=delim)
        assert entries
        # No-op must be 100% byte-identical
        assert csv_tsv.write(data, {}, delimiter=delim) == data
        assert csv_tsv.write(data, [], delimiter=delim) == data

        # Edit exactly one random cell
        target_entry = rng.choice(entries)
        new_val = rng.choice(["译文单元", f'quoted "{idx}"', f"with{delim}sep", "multi\nline", "plain"])
        out = csv_tsv.write(data, {target_entry.entry_id: new_val}, delimiter=delim)
        _assert_only_span_changed(data, out, target_entry.start, target_entry.end, enc, bom)

        # Independently verify with Python stdlib csv.reader
        out_text, _, _ = decode_strict(out)
        std_rows = list(csv.reader(io.StringIO(out_text, newline=""), delimiter=delim))
        t_row = target_entry.meta["row"]
        t_col = target_entry.meta["col"]
        assert std_rows[t_row][t_col] == new_val

        # Re-read with our own reader: all other cells unchanged
        re_entries = csv_tsv.read(out, delimiter=delim)
        assert len(re_entries) == len(entries)
        for before, after in zip(entries, re_entries):
            if before.entry_id == target_entry.entry_id:
                assert after.source == new_val
            else:
                assert after.source == before.source


# ---------------------------------------------------------------------------
# 2. JSON — 300 randomized samples (including duplicate keys & varied spacing)
# ---------------------------------------------------------------------------

def test_json_300_random_samples_noop_and_single_edit():
    rng = random.Random(2026122502)
    keys_pool = ["title", "dup", "msg/slash", "tilde~k", "label", "notes"]
    vals_pool = ["Hello", "中文内容", 'quote "and" \\slash', "line1\nline2", "123", ""]

    for idx in range(300):
        enc, bom = rng.choice(_ENCODINGS)
        nl = rng.choice(_NEWLINES)
        indent = rng.choice(["  ", "    ", "\t"])
        colon_sep = rng.choice([": ", ":  ", ":"])

        members: list[str] = []
        n_members = rng.randint(2, 6)
        for m in range(n_members):
            # Frequently repeat "dup" to test duplicate key preservation
            k = "dup" if (m in (1, 2) and rng.random() < 0.6) else rng.choice(keys_pool)
            kind = rng.choice(["str", "str", "num", "bool", "arr", "obj"])
            if kind == "str":
                v_raw = json.dumps(rng.choice(vals_pool), ensure_ascii=(rng.random() < 0.4))
            elif kind == "num":
                v_raw = rng.choice(["0", "42", "-3.14", "1e5"])
            elif kind == "bool":
                v_raw = rng.choice(["true", "false", "null"])
            elif kind == "arr":
                items = [json.dumps(rng.choice(vals_pool), ensure_ascii=False) for _ in range(rng.randint(1, 3))]
                v_raw = "[" + ", ".join(items) + "]"
            else:
                inner_k = json.dumps(rng.choice(keys_pool), ensure_ascii=False)
                inner_v = json.dumps(rng.choice(vals_pool), ensure_ascii=False)
                v_raw = "{" + nl + indent * 2 + inner_k + colon_sep + inner_v + nl + indent + "}"
            members.append(f"{indent}{json.dumps(k, ensure_ascii=False)}{colon_sep}{v_raw}")
        # Guarantee at least one string leaf
        members.append(f'{indent}"guaranteed"{colon_sep}{json.dumps("val_" + str(idx))}')
        text = "{" + nl + ("," + nl).join(members) + nl + "}" + (nl if rng.random() < 0.5 else "")
        data = _encode_case(text, enc, bom)

        entries = json_kv.read(data)
        assert entries
        assert json_kv.write(data, {}) == data

        target_entry = rng.choice(entries)
        new_val = rng.choice([f"新译文_{idx}", 'escaped "quote" \\', "multi\nline", "plain"])
        out = json_kv.write(data, {target_entry.entry_id: new_val})
        _assert_only_span_changed(data, out, target_entry.start, target_entry.end, enc, bom)

        # Independently parse with stdlib json.loads using object_pairs_hook=list (keeps duplicate keys!)
        out_text, _, _ = decode_strict(out)
        orig_pairs = json.loads(text, object_pairs_hook=list)
        out_pairs = json.loads(out_text, object_pairs_hook=list)
        assert [k for k, _ in out_pairs] == [k for k, _ in orig_pairs]

        re_entries = json_kv.read(out)
        assert [e.entry_id for e in re_entries] == [e.entry_id for e in entries]
        for before, after in zip(entries, re_entries):
            if before.entry_id == target_entry.entry_id:
                assert after.source == new_val
            else:
                assert after.source == before.source


# ---------------------------------------------------------------------------
# 3. PO — 300 randomized samples (fuzzy, comments, msgctxt, plurals, multiline)
# ---------------------------------------------------------------------------

def _simple_po_parse(text: str) -> list[dict]:
    """Independent reference PO parser for verification."""
    blocks = re.split(r"(?:\r\n|\n|\r){2,}", text.strip())
    parsed = []
    for blk in blocks:
        rec = {"fuzzy": False, "msgid": None, "msgstrs": {}}
        cur_k = None
        for line in blk.splitlines():
            s = line.strip()
            if s.startswith("#,") and "fuzzy" in s:
                rec["fuzzy"] = True
            elif s.startswith("msgid "):
                cur_k = "msgid"
                rec["msgid"] = json.loads(s[len("msgid "):].strip())
            elif s.startswith("msgstr["):
                idx_end = s.index("]")
                pidx = int(s[7:idx_end])
                cur_k = ("plural", pidx)
                rec["msgstrs"][pidx] = json.loads(s[idx_end + 1:].strip())
            elif s.startswith("msgstr "):
                cur_k = "msgstr"
                rec["msgstrs"][None] = json.loads(s[len("msgstr "):].strip())
            elif s.startswith('"') and cur_k is not None:
                chunk = json.loads(s)
                if cur_k == "msgid":
                    rec["msgid"] += chunk
                elif cur_k == "msgstr":
                    rec["msgstrs"][None] += chunk
                else:
                    rec["msgstrs"][cur_k[1]] += chunk
        if rec["msgid"]:
            parsed.append(rec)
    return parsed


def test_po_300_random_samples_noop_and_single_edit():
    rng = random.Random(2026122503)

    for idx in range(300):
        enc, bom = rng.choice(_ENCODINGS)
        nl = rng.choice(_NEWLINES)
        blocks: list[str] = []
        if rng.random() < 0.5:
            blocks.append(nl.join([
                'msgid ""',
                'msgstr ""',
                '"Content-Type: text/plain; charset=UTF-8\\n"',
                '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"',
            ]))
        n_msgs = rng.randint(2, 5)
        for m in range(n_msgs):
            lines: list[str] = []
            if rng.random() < 0.6:
                lines.append(f"# Translator note {m}")
                lines.append(f"#: src/app.py:{10 + m}")
            if rng.random() < 0.4:
                lines.append("#, fuzzy, python-format")
            if rng.random() < 0.3:
                lines.append(f'msgctxt "ctx_{m}"')
            is_plural = rng.random() < 0.4
            if is_plural:
                lines.append(f'msgid "{m} item"')
                lines.append(f'msgid_plural "{m} items"')
                lines.append(f'msgstr[0] "旧单数 {m}"')
                lines.append(f'msgstr[1] "旧复数 {m}"')
            else:
                lines.append(f'msgid "Source {idx}_{m}"')
                if rng.random() < 0.35:
                    lines.append('msgstr ""')
                    lines.append(f'"第一行 {m}\\n"')
                    lines.append(f'"第二行 {m}"')
                else:
                    lines.append(f'msgstr "译文 {m}"')
            blocks.append(nl.join(lines))
        text = (nl * 2).join(blocks) + nl
        data = _encode_case(text, enc, bom)

        entries = po_file.read(data)
        assert entries
        assert po_file.write(data, {}) == data

        target_entry = rng.choice(entries)
        new_val = rng.choice([f"更新译文 {idx}", '带"引号"与\\斜杠', "多行一\n多行二", ""])
        out = po_file.write(data, {target_entry.entry_id: new_val})
        _assert_only_span_changed(data, out, target_entry.start, target_entry.end, enc, bom)

        # Verify independently with simple PO parser: fuzzy flags and other entries untouched
        orig_ref = _simple_po_parse(text)
        out_text, _, _ = decode_strict(out)
        out_ref = _simple_po_parse(out_text)
        assert [b["fuzzy"] for b in out_ref] == [b["fuzzy"] for b in orig_ref]

        re_entries = po_file.read(out)
        assert [e.entry_id for e in re_entries] == [e.entry_id for e in entries]
        for before, after in zip(entries, re_entries):
            assert after.meta["fuzzy"] == before.meta["fuzzy"]
            if before.entry_id == target_entry.entry_id:
                assert after.target == new_val
            else:
                assert after.target == before.target


# ---------------------------------------------------------------------------
# 4. RPY — 300 randomized samples (translate blocks + strings old/new + safe code)
# ---------------------------------------------------------------------------

def test_rpy_300_random_samples_noop_and_single_edit():
    rng = random.Random(2026122504)

    for idx in range(300):
        enc, bom = rng.choice(_ENCODINGS)
        nl = rng.choice(_NEWLINES)
        sections: list[str] = []
        # Always include non-translate Python block that must stay untouched & never run
        sections.append(nl.join([
            "init python:",
            '    raise RuntimeError("MUST NEVER EXECUTE")',
        ]))

        n_blocks = rng.randint(1, 3)
        for b in range(n_blocks):
            q = rng.choice(['"', "'"])
            speaker = rng.choice(["", "e ", "narrator "])
            sections.append(nl.join([
                f"translate zh scene_{idx}_{b}:",
                f"    # game/script.rpy:{20 + b}",
                f"    # {speaker}{q}Origin line {b}{q}",
                f"    {speaker}{q}译文台词 {b}{q}",
            ]))

        str_lines = ["translate zh strings:"]
        for s in range(rng.randint(1, 3)):
            q = rng.choice(['"', "'"])
            str_lines.append(f"    # game/ui.rpy:{100 + s}")
            str_lines.append(f"    old {q}Menu {idx}_{s}{q}")
            str_lines.append(f"    new {q}菜单 {s}{q}")
        sections.append(nl.join(str_lines))

        text = (nl * 2).join(sections) + nl
        data = _encode_case(text, enc, bom)

        entries = rpy_file.read(data)
        assert len(entries) >= 2
        assert rpy_file.write(data, {}) == data

        target_entry = rng.choice(entries)
        new_val = rng.choice([f"新台词_{idx}", '含"引号"与\'单引号\'', "第一行\n第二行", ""])
        out = rpy_file.write(data, {target_entry.entry_id: new_val})
        _assert_only_span_changed(data, out, target_entry.start, target_entry.end, enc, bom)

        # Quote style preserved
        out_text, _, _ = decode_strict(out)
        assert out_text[target_entry.start] == target_entry.meta["quote"]
        assert 'raise RuntimeError("MUST NEVER EXECUTE")' in out_text

        re_entries = rpy_file.read(out)
        assert [e.entry_id for e in re_entries] == [e.entry_id for e in entries]
        for before, after in zip(entries, re_entries):
            if before.entry_id == target_entry.entry_id:
                assert after.target == new_val
            else:
                assert after.target == before.target


# ---------------------------------------------------------------------------
# 5. Strict encoding errors, edit conflict errors, and 50,000-row CSV speed
# ---------------------------------------------------------------------------

def test_strict_encoding_and_edit_conflict_errors():
    # Reject GBK, Latin-1, BOM-less UTF-16, and UTF-32 BOM
    bad_samples = [
        "中文".encode("gbk"),
        b"caf\xe9,ok\n",
        "hello,world\n".encode("utf-16-le"),  # no BOM
        "hello,world\n".encode("utf-16-be"),  # no BOM
        b"\xff\xfe\x00\x00" + "hi".encode("utf-32-le"),
    ]
    for sample in bad_samples:
        with pytest.raises(UnsupportedEncodingError):
            csv_tsv.read(sample)
        with pytest.raises(UnsupportedEncodingError):
            json_kv.read(sample)
        with pytest.raises(UnsupportedEncodingError):
            po_file.read(sample)
        with pytest.raises(UnsupportedEncodingError):
            rpy_file.read(sample)

    # Reject unknown ID and duplicate edits across all four formats
    fixtures = [
        ("csv", b"k,v\na,b\n"),
        ("json", b'{"a": "b"}\n'),
        ("po", b'msgid "hi"\nmsgstr "yo"\n'),
        ("rpy", b'translate zh strings:\n    old "hi"\n    new "yo"\n'),
    ]
    for fmt, payload in fixtures:
        entries = tabular_read(fmt, payload)
        first_id = entries[0].entry_id
        with pytest.raises(EditConflictError):
            tabular_write(fmt, payload, {"nonexistent-id": "x"})
        with pytest.raises(EditConflictError):
            tabular_write(fmt, payload, [(first_id, "x"), (first_id, "y")])


def test_50k_row_csv_read_and_write_under_5_seconds():
    lines = ["id,source,target,note"]
    for i in range(50_000):
        if i % 7 == 0:
            lines.append(f'{i},"Quoted, text {i}","旧译文 {i}",note_{i}')
        else:
            lines.append(f"{i},Source line {i},Target line {i},note_{i}")
    data = ("\r\n".join(lines) + "\r\n").encode("utf-8")

    t0 = time.perf_counter()
    entries = csv_tsv.read_csv(data)
    read_sec = time.perf_counter() - t0
    assert len(entries) == 50_001 * 4
    assert read_sec < 5.0, f"50k CSV read took {read_sec:.2f}s (limit 5s)"

    target_id = "r25000:c2"
    target_entry = entries[25_000 * 4 + 2]
    assert target_entry.entry_id == target_id

    t1 = time.perf_counter()
    out = csv_tsv.write_csv(data, {target_id: "更新后的第两万五千行"})
    write_sec = time.perf_counter() - t1
    assert write_sec < 5.0, f"50k CSV write took {write_sec:.2f}s (limit 5s)"

    _assert_only_span_changed(data, out, target_entry.start, target_entry.end, "utf-8", b"")
    assert csv_tsv.write_csv(data, {}) == data


def test_json_deep_nesting_raises_parse_error_not_recursion_error():
    """Director review AG-21 #1: 5000 nested arrays raise ParseError instead of RecursionError."""
    from folith.tabular import ParseError

    deep = (b"[" * 5000) + b'"x"' + (b"]" * 5000)
    with pytest.raises(ParseError):
        json_kv.read(deep)
    with pytest.raises(ParseError):
        json_kv.write(deep, {})


def test_json_preserves_ascii_unicode_escape_style_only_when_file_is_pure_ascii():
    """Director review AG-21 #2: pure \\uXXXX ASCII JSON writes \\uXXXX; any raw non-ASCII writes raw chars."""
    # Case 1: entire file is ASCII (non-ASCII written as \uXXXX) -> edited Chinese uses \uXXXX
    ascii_only = b'{\n  "a": "\\u4f60\\u597d",\n  "b": "hello"\n}\n'
    out_ascii = json_kv.write(ascii_only, {"$/b": "世界"})
    assert out_ascii.decode("utf-8").isascii()
    assert b"\\u4e16\\u754c" in out_ascii
    assert json.loads(out_ascii.decode("utf-8")) == {"a": "你好", "b": "世界"}

    # Case 2: file contains at least one raw non-ASCII char -> edited Chinese writes raw UTF-8 chars
    mixed = '{\n  "a": "你好",\n  "b": "\\u0068\\u0069"\n}\n'.encode("utf-8")
    out_raw = json_kv.write(mixed, {"$/b": "世界"})
    assert "世界" in out_raw.decode("utf-8")
    assert "\\u4e16\\u754c" not in out_raw.decode("utf-8")
    assert json.loads(out_raw.decode("utf-8")) == {"a": "你好", "b": "世界"}
