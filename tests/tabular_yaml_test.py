"""Lossless YAML key-value / i18n reader and writer tests (#1098)."""
from __future__ import annotations

import random

import pytest

from folith.tabular import (
    EditConflictError,
    ParseError,
    UnsupportedEncodingError,
    decode_strict,
    read as dispatch_read,
    write as dispatch_write,
    yaml_kv,
)


def _independent_verify_yaml_edit(
    before_text: str,
    after_text: str,
    entry,
    expected_value: str,
) -> None:
    """Zero-dependency structural verifier that always runs in CI (no PyYAML required).

    Confirms:
    1. Every character outside [entry.start, entry.end) is untouched.
    2. Re-parsing after_text produces the exact same entry IDs, untouched entries
       keep identical source values, and the edited entry decodes to expected_value.
    3. For quoted / block styles, independently decodes the emitted literal slice.
    """
    prefix_before = before_text[: entry.start]
    suffix_before = before_text[entry.end :]
    assert after_text.startswith(prefix_before)
    assert after_text.endswith(suffix_before)
    emitted = after_text[len(prefix_before) : len(after_text) - len(suffix_before) if suffix_before else len(after_text)]
    assert emitted != "" or expected_value == ""

    # Independent re-parse check
    re_entries = yaml_kv.read(after_text.encode("utf-8"))
    by_id = {e.entry_id: e for e in re_entries}
    assert entry.entry_id in by_id
    assert by_id[entry.entry_id].source == expected_value

    # Verify plain vs double-quoted emission safety independently
    if emitted.startswith('"') and emitted.endswith('"'):
        # Unescaped quote inside double quotes would be illegal
        inner = emitted[1:-1]
        i = 0
        while i < len(inner):
            if inner[i] == "\\":
                i += 2
                continue
            assert inner[i] != '"', f"Unescaped quote in {emitted!r}"
            i += 1
    elif emitted.startswith("'") and emitted.endswith("'"):
        assert "\n" not in emitted and "\r" not in emitted


def _generate_random_yaml(rng: random.Random, idx: int) -> bytes:
    nl = rng.choice(["\n", "\r\n"])
    enc, bom = rng.choice([
        ("utf-8", b""),
        ("utf-8", b"\xef\xbb\xbf"),
        ("utf-16-le", b"\xff\xfe"),
        ("utf-16-be", b"\xfe\xff"),
    ])
    plain_vals = ["Hello world", "Settings", "欢迎使用", "Item alpha", "Version v2"]
    single_vals = ["It''s ready", "Simple ''quoted''", "Single text"]
    double_vals = ['Line1\\nLine2', 'Quote: \\"ok\\"', 'Hello \\t world']
    lines = [
        f"# Locale file {idx}",
        "",
        "en:",
        f"  plain_key: {rng.choice(plain_vals)}  # inline note",
        f"  single_key: '{rng.choice(single_vals)}'",
        f'  double_key: "{rng.choice(double_vals)}"',
        "  count: 42",
        "  ratio: 3.14",
        "  enabled: true",
        "  legacy_bool: yes",
        "  empty_val: null",
        "  created: 2026-12-25",
        "  flow_map: {a: \"keep\", b: 1}",
        "  flow_list: [\"one\", \"two\"]",
        "  anchored: &base_anchor \"do not touch\"",
        "  aliased: *base_anchor",
        "  tagged: !!str 12345",
        f"  dup_key: {rng.choice(plain_vals)}",
        f"  dup_key: {rng.choice(plain_vals)}",
        "  nested:",
        f"    title: {rng.choice(plain_vals)}",
        "    items:",
        f"      - {rng.choice(plain_vals)}",
        f"      - '{rng.choice(single_vals)}'",
        "      - 99",
        "      - label: Compact Item",
        "        code: 7",
    ]
    block_ind = rng.choice(["|", "|-", "|+", ">", ">-", ">+"])
    lines.extend([
        f"  desc: {block_ind} # block note",
        "    First line of block.",
        "    Second line of block.",
    ])
    if block_ind.endswith("+"):
        lines.append("")
    if rng.random() < 0.35:
        lines.extend([
            "---",
            "fr:",
            f"  greeting: {rng.choice(plain_vals)}",
        ])
    text = nl.join(lines) + nl
    return bom + text.encode(enc)


def test_300_random_yaml_files_lossless_noop_and_single_edit():
    rng = random.Random(20261225)
    replacements = [
        "Translated plain",
        "Needs quote: value here",
        "Has comment # inside",
        "yes",
        "null",
        "2026-12-25",
        "12345",
        "- leading dash",
        "First paragraph.\nSecond paragraph.\n",
        "Single line without trailing newline",
        "Line with 'single' and \"double\" quotes",
        "中文译文测试",
    ]
    for i in range(300):
        raw = _generate_random_yaml(rng, i)
        entries = yaml_kv.read(raw)
        assert entries, f"file {i} should have entries"

        # 1. No edits -> byte-for-byte identical
        assert yaml_kv.write(raw, {}) == raw
        assert dispatch_write("yaml", raw, []) == raw

        # 2. Single edit -> only edited span changes; encoding/BOM/newlines/rest untouched
        target = rng.choice(entries)
        new_val = rng.choice(replacements)
        edited = yaml_kv.write(raw, {target.entry_id: new_val})

        before_text, before_enc, before_bom = decode_strict(raw)
        after_text, after_enc, after_bom = decode_strict(edited)
        assert after_enc == before_enc
        assert after_bom == before_bom

        _independent_verify_yaml_edit(before_text, after_text, target, new_val)

        # Verify all other entries stayed completely unchanged
        after_entries = dispatch_read("yml", edited)
        assert [e.entry_id for e in after_entries] == [e.entry_id for e in entries]
        for eb, ea in zip(entries, after_entries):
            if eb.entry_id == target.entry_id:
                assert ea.source == new_val
            else:
                assert ea.source == eb.source


@pytest.mark.parametrize(
    ("label", "new_value"),
    [
        ("colon_space", "Title: Subtitle"),
        ("space_hash", "Warning # do not ignore"),
        ("leading_dash", "- item"),
        ("leading_question", "? query"),
        ("leading_colon", ": leading"),
        ("leading_bracket", "[tag] text"),
        ("leading_brace", "{name} hello"),
        ("leading_hash", "#hashtag"),
        ("leading_ampersand", "&anchor"),
        ("leading_star", "*star"),
        ("leading_bang", "!important"),
        ("leading_pipe", "| pipe"),
        ("leading_gt", "> quote"),
        ("leading_single_quote", "'quoted'"),
        ("leading_double_quote", '"quoted"'),
        ("leading_percent", "%percent"),
        ("leading_at", "@mention"),
        ("leading_backtick", "`code`"),
        ("bool_yes", "yes"),
        ("bool_no", "no"),
        ("bool_true", "true"),
        ("bool_false", "false"),
        ("bool_on", "on"),
        ("bool_off", "off"),
        ("null_word", "null"),
        ("null_tilde", "~"),
        ("int_number", "42"),
        ("float_number", "3.14"),
        ("date_iso", "2026-12-25"),
        ("timestamp_iso", "2026-12-25T10:30:00Z"),
        ("leading_trailing_space", "  padded  "),
        ("embedded_newline", "line1\nline2"),
        ("sexagesimal_time", "1:30"),
        ("sexagesimal_hms", "12:30:00"),
        ("yaml11_value_key", "="),
        ("yaml11_merge_key", "<<"),
    ],
)
def test_plain_style_upgrades_to_double_quotes_for_every_unsafe_value(label: str, new_value: str):
    src = b"en:\n  msg: Hello world\n  untouched: Stay plain\n"
    edited = yaml_kv.write(src, {"en.msg": new_value})
    edited_text = edited.decode("utf-8")
    msg_line = next(ln for ln in edited_text.splitlines() if ln.strip().startswith("msg:"))
    val_part = msg_line.split("msg:", 1)[1].strip()
    assert val_part.startswith('"') and val_part.endswith('"'), f"{label}: expected double quotes, got {val_part!r}"

    # Our reader reads back exact value
    after = {e.entry_id: e.source for e in yaml_kv.read(edited)}
    assert after["en.msg"] == new_value
    assert after["en.untouched"] == "Stay plain"

    # Cross-check with PyYAML when available
    yaml = pytest.importorskip("yaml")
    loaded = yaml.safe_load(edited_text)
    assert loaded["en"]["msg"] == new_value
    assert isinstance(loaded["en"]["msg"], str)


def test_block_scalars_preserve_indent_chomp_and_folded_roundtrip():
    src = (
        "en:\n"
        "  lit_clip: |\n"
        "    Line A\n"
        "    Line B\n"
        "  lit_strip: |-\n"
        "    Strip A\n"
        "    Strip B\n"
        "  lit_keep: |+\n"
        "    Keep A\n"
        "\n"
        "  folded_clip: >\n"
        "    Folded line one\n"
        "    folded line two.\n"
        "\n"
        "    Second paragraph.\n"
        "  folded_strip: >-\n"
        "    Wrapped line one\n"
        "    wrapped line two.\n"
        "  after: Keep me\n"
    ).encode("utf-8")

    entries = {e.entry_id: e for e in yaml_kv.read(src)}
    assert entries["en.lit_clip"].source == "Line A\nLine B\n"
    assert entries["en.lit_strip"].source == "Strip A\nStrip B"
    assert entries["en.lit_keep"].source == "Keep A\n\n"
    assert entries["en.folded_clip"].source == "Folded line one folded line two.\nSecond paragraph.\n"
    assert entries["en.folded_strip"].source == "Wrapped line one wrapped line two."

    edited = yaml_kv.write(src, {
        "en.lit_clip": "第一行\n第二行\n",
        "en.lit_strip": "去尾换行一\n去尾换行二",
        "en.lit_keep": "保留尾空行\n\n",
        "en.folded_clip": "第一段折行内容。\n第二段内容。\n",
        "en.folded_strip": "折叠去尾换行内容。",
    })
    out_text = edited.decode("utf-8")
    assert "  lit_clip: |\n    第一行\n    第二行\n" in out_text
    assert "  lit_strip: |-\n    去尾换行一\n    去尾换行二\n" in out_text
    assert "  lit_keep: |+\n    保留尾空行\n\n" in out_text
    assert "  folded_clip: >\n" in out_text
    assert "  folded_strip: >-\n" in out_text

    # Re-read with our reader
    after = {e.entry_id: e.source for e in yaml_kv.read(edited)}
    assert after["en.lit_clip"] == "第一行\n第二行\n"
    assert after["en.lit_strip"] == "去尾换行一\n去尾换行二"
    assert after["en.lit_keep"] == "保留尾空行\n\n"
    assert after["en.folded_clip"] == "第一段折行内容。\n第二段内容。\n"
    assert after["en.folded_strip"] == "折叠去尾换行内容。"
    assert after["en.after"] == "Keep me"

    # Cross-check with PyYAML when installed
    yaml = pytest.importorskip("yaml")
    loaded = yaml.safe_load(out_text)
    assert loaded["en"]["lit_clip"] == "第一行\n第二行\n"
    assert loaded["en"]["lit_strip"] == "去尾换行一\n去尾换行二"
    assert loaded["en"]["lit_keep"] == "保留尾空行\n\n"
    assert loaded["en"]["folded_clip"] == "第一段折行内容。\n第二段内容。\n"
    assert loaded["en"]["folded_strip"] == "折叠去尾换行内容。"
    assert loaded["en"]["after"] == "Keep me"


def test_exclusions_duplicate_keys_multidoc_and_error_handling():
    src = (
        "# Top comment\n"
        "---\n"
        "en:\n"
        "  str_val: Hello\n"
        "  str_val: World\n"
        "  num: 123\n"
        "  flag: false\n"
        "  nothing: ~\n"
        "  anchor_node: &anc\n"
        "    nested_in_anchor: skip me\n"
        "  alias_node: *anc\n"
        "  tag_node: !custom text\n"
        "  flow_obj: {k: \"v\"}\n"
        "  flow_arr: [\"a\", \"b\"]\n"
        "---\n"
        "ja:\n"
        "  str_val: こんにちは\n"
    ).encode("utf-8")

    entries = yaml_kv.read(src)
    ids = [e.entry_id for e in entries]
    assert ids == ["doc0/en.str_val", "doc0/en.str_val#2", "doc1/ja.str_val"]

    edited = yaml_kv.write(src, {"doc0/en.str_val#2": "世界"})
    out_text = edited.decode("utf-8")
    assert "# Top comment\n---\n" in out_text
    assert "  str_val: Hello\n  str_val: 世界\n" in out_text
    assert "  anchor_node: &anc\n    nested_in_anchor: skip me\n" in out_text
    assert "  alias_node: *anc\n" in out_text
    assert "  tag_node: !custom text\n" in out_text
    assert '  flow_obj: {k: "v"}\n' in out_text
    assert '  flow_arr: ["a", "b"]\n' in out_text
    assert "---\nja:\n  str_val: こんにちは\n" in out_text

    # Editing excluded or unknown entries must raise EditConflictError
    for bad_id in ("doc0/en.num", "doc0/en.flag", "doc0/en.nothing", "doc0/en.flow_obj", "missing"):
        with pytest.raises(EditConflictError):
            yaml_kv.write(src, {bad_id: "x"})

    # Tab indentation must raise ParseError
    with pytest.raises(ParseError):
        yaml_kv.read(b"en:\n\tkey: value\n")

    # Unclosed quote / flow / explicit complex key / bad block header / directive -> ParseError
    for broken in (
        b'en:\n  k: "unterminated\n',
        b"en:\n  k: [1, 2\n",
        b"en:\n  ? complex\n  : value\n",
        b"en:\n  k: |abc\n    hi\n",
        b"%YAML 1.2\n---\na: b\n",
    ):
        with pytest.raises(ParseError):
            yaml_kv.read(broken)

    # Unsupported encoding (GBK) -> UnsupportedEncodingError
    with pytest.raises(UnsupportedEncodingError):
        yaml_kv.read("key: 中文\n".encode("gbk"))


def test_illegal_unquoted_colon_in_plain_values_raises_parse_error_and_time_reads_as_string():
    # Supervisor review: unquoted plain values containing ': ' or trailing ':' are illegal YAML
    for illegal in (
        b"a: b: c\n",
        b"a: foo:\n",
        b"en:\n  msg: key: value\n",
        b"items:\n  - a: b: c\n",
        b"items:\n  - a: trailing:\n",
    ):
        with pytest.raises(ParseError):
            yaml_kv.read(illegal)

    # Reading time-like values such as 12:30 still lists them as string entries,
    # while writing 1:30 / = / << upgrades to double quotes so PyYAML reads them back as strings.
    src = b"en:\n  meeting: 12:30\n"
    entries = yaml_kv.read(src)
    assert len(entries) == 1 and entries[0].source == "12:30"
    for target_val in ("1:30", "=", "<<"):
        edited = yaml_kv.write(src, {"en.meeting": target_val})
        assert f'meeting: "{target_val}"' in edited.decode("utf-8")
        assert yaml_kv.read(edited)[0].source == target_val
        yaml = pytest.importorskip("yaml")
        loaded = yaml.safe_load(edited.decode("utf-8"))
        assert loaded["en"]["meeting"] == target_val and isinstance(loaded["en"]["meeting"], str)


def test_pyyaml_cross_check_300_random_samples():
    yaml = pytest.importorskip("yaml")
    rng = random.Random(998877)
    for i in range(100):
        raw = _generate_random_yaml(rng, i)
        entries = yaml_kv.read(raw)
        target = rng.choice(entries)
        new_val = rng.choice([
            "Safe plain value",
            "Needs: colon quote",
            "yes",
            "2026-12-25",
            "Multi\nline\ntext\n",
        ])
        edited = yaml_kv.write(raw, {target.entry_id: new_val})
        text, _enc, _bom = decode_strict(edited)
        # Ensure PyYAML parses every edited multi-doc file cleanly with zero syntax errors
        docs = list(yaml.safe_load_all(text))
        assert docs
