"""Integration tests for slice 2 of #144: wiring xliff_roundtrip into .xlf/.xliff IO."""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith.interop.xliff_roundtrip import verify_roundtrip_xliff
from folith.interop.mqxliff import MQ_NS
from folith.interop.sdlxliff import SDL_NS
from folith.qt import xliff_io

SYNTHETIC_XLIFF = b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:ext="urn:example:ext">
  <file original="chapter1.xml" source-language="en" target-language="zh-CN" datatype="xml">
    <body>
      <trans-unit id="u1" ext:keep="yes">
        <source><g id="1">Bold</g> start. <bx id="2" rid="r2"/>Inner<ex id="2" rid="r2"/>.</source>
        <seg-source><mrk mtype="seg" mid="1"><g id="1">Bold</g> start.</mrk><mrk mtype="seg" mid="2"><bx id="2" rid="r2"/>Inner<ex id="2" rid="r2"/>.</mrk></seg-source>
        <target><mrk mtype="seg" mid="1"><g id="1">Old1</g></mrk><mrk mtype="seg" mid="2"><bx id="2" rid="r2"/>Old2<ex id="2" rid="r2"/></mrk></target>
        <note>Translator note</note>
      </trans-unit>
      <trans-unit id="u2">
        <source>Keep <bpt id="1">&lt;b&gt;</bpt>term<ept id="1">&lt;/b&gt;</ept></source>
        <target>Old <bpt id="1">&lt;b&gt;</bpt>term<ept id="1">&lt;/b&gt;</ept></target>
      </trans-unit>
      <trans-unit id="u3" translate="no">
        <source>Do not edit</source>
        <target>Do not edit</target>
      </trans-unit>
      <trans-unit id="u4">
        <source>Commented target</source>
        <target>Alpha<!-- keep -->Omega</target>
      </trans-unit>
    </body>
  </file>
</xliff>
'''


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    return core.OUTPUT_DIR


def test_xliff_io_roundtrip_open_edit_export_verify(outputs, tmp_path):
    src_path = tmp_path / "synthetic.xliff"
    src_path.write_bytes(SYNTHETIC_XLIFF)

    imported = xliff_io.import_file(str(src_path))
    assert imported["created"] is True
    assert imported["dialect"] == "xliff12"
    assert imported["roundtrip"] is True

    job_id = imported["job_id"]
    state = core.load_job_state(job_id)
    pairs = state["pairs"]
    assert len(pairs) == 5
    assert pairs[0]["xliff_instance_id"] == "chapter1.xml::u1#1"
    assert pairs[1]["xliff_instance_id"] == "chapter1.xml::u1#2"
    assert pairs[2]["xliff_instance_id"] == "chapter1.xml::u2"
    assert pairs[3]["readonly"] is True
    assert pairs[4]["readonly"] is True
    assert pairs[4]["readonly_reason"] == "comment_or_pi_in_target"

    core.save_translation_edit(job_id, 0, "⟦1⟧加粗⟦/1⟧ 开头。")
    core.save_translation_edit(job_id, 1, "⟦1⟧内部⟦/1⟧。")
    core.save_translation_edit(job_id, 2, "保留 ⟦1⟧术语⟦/1⟧")
    updated_state = core.load_job_state(job_id)
    updated_state["pairs"][2]["reviewed"] = True
    core.save_job_state(job_id, updated_state)

    out_path = tmp_path / "exported.xliff"
    exported = xliff_io.export_file(job_id, str(out_path), write_targets=True)
    assert exported["dialect"] == "xliff12"
    assert exported["changed_count"] == 3
    assert exported["verification"]["ok"] is True
    assert exported["verification"]["unexpected"] == []

    out_bytes = out_path.read_bytes()
    direct_check = verify_roundtrip_xliff(SYNTHETIC_XLIFF, out_bytes, report=exported["report"])
    assert direct_check["ok"] is True
    assert direct_check["unexpected"] == []
    assert b"Alpha<!-- keep -->Omega" in out_bytes
    assert b"<bpt" in out_bytes and b"<bx" in out_bytes and b"<ex" in out_bytes
    assert b'approved="yes"' in out_bytes

    delivered = tmp_path / "delivered.xlf"
    deliver_res = core.deliver_xliff(job_id, delivered)
    assert deliver_res["verification"]["ok"] is True
    assert delivered.read_bytes() == out_bytes


def test_explicit_roundtrip_creates_missing_target_and_blocks_bad_tags(outputs, tmp_path):
    raw = b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="plain.xml" source-language="en" target-language="zh-CN" datatype="plaintext">
    <body>
      <trans-unit id="1"><source>Hi <x id="1"/> there</source></trans-unit>
    </body>
  </file>
</xliff>'''
    src = tmp_path / "plain.xlf"
    src.write_bytes(raw)
    imported = xliff_io.import_file(str(src), roundtrip=True)
    assert imported["roundtrip"] is True
    job_id = imported["job_id"]

    # Tag QA failure refuses overwrite.
    core.save_translation_edit(job_id, 0, "没有占位符")
    out = tmp_path / "out.xlf"
    out.write_bytes(b"keep")
    with pytest.raises(ValueError, match="占位符"):
        xliff_io.export_file(job_id, str(out), write_targets=True)
    assert out.read_bytes() == b"keep"

    core.save_translation_edit(job_id, 0, "嗨 ⟦1⟧ 那里")
    res = xliff_io.export_file(job_id, str(out), write_targets=True)
    assert res["verification"]["ok"] is True
    assert b"<target>" in out.read_bytes()


def test_roundtrip_refuses_tampering_with_readonly_segment(outputs, tmp_path):
    src = tmp_path / "locked.xliff"
    src.write_bytes(SYNTHETIC_XLIFF)
    job_id = xliff_io.import_file(str(src))["job_id"]
    state = core.load_job_state(job_id)
    state["pairs"][4]["target"] = "Alpha modified"
    core.save_job_state(job_id, state)

    out = tmp_path / "out.xliff"
    out.write_bytes(b"existing")
    with pytest.raises(ValueError, match="锁定段"):
        core.export_xliff_task(job_id, out, write_targets=True)
    assert out.read_bytes() == b"existing"


def test_roundtrip_revokes_stale_approval_and_state_on_edited_target(outputs, tmp_path):
    """#144 follow-up: editing an approved/final unit revokes approval & resets state to needs-review-translation."""
    from lxml import etree as LET

    raw = '''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="doc.xml" source-language="en" target-language="zh-CN" datatype="xml">
    <body>
      <trans-unit id="u1" approved="yes">
        <source>Hello <g id="1">world</g></source>
        <target state="final">你好 <g id="1">世界</g></target>
      </trans-unit>
      <trans-unit id="u2" approved="yes">
        <source>Untouched</source>
        <target state="final">保持原状</target>
      </trans-unit>
    </body>
  </file>
</xliff>'''.encode("utf-8")
    src = tmp_path / "approved.xlf"
    src.write_bytes(raw)
    job_id = xliff_io.import_file(str(src))["job_id"]
    core.save_translation_edit(job_id, 0, "您好 ⟦1⟧世界⟦/1⟧")

    out = tmp_path / "approved-out.xlf"
    res = xliff_io.export_file(job_id, str(out), write_targets=True)
    assert res["changed_count"] == 1
    assert res["verification"]["ok"] is True

    root = LET.fromstring(out.read_bytes())
    tu1, tu2 = root.findall(".//{urn:oasis:names:tc:xliff:document:1.2}trans-unit")
    assert tu1.get("approved") == "no"
    assert tu1.find("{urn:oasis:names:tc:xliff:document:1.2}target").get("state") == "needs-review-translation"
    assert tu2.get("approved") == "yes"
    assert tu2.find("{urn:oasis:names:tc:xliff:document:1.2}target").get("state") == "final"

    reimported_job = xliff_io.import_file(str(out))["job_id"]
    re_state = core.load_job_state(reimported_job)
    assert re_state["pairs"][0]["reviewed"] is False
    assert re_state["pairs"][1]["reviewed"] is True


def test_roundtrip_still_refuses_unmapped_stale_state_qualifier(outputs, tmp_path):
    raw = '''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="doc.xml" source-language="en" target-language="zh-CN" datatype="xml">
    <body>
      <trans-unit id="u1">
        <source>Hello</source>
        <target state-qualifier="exact-match">你好</target>
      </trans-unit>
    </body>
  </file>
</xliff>'''.encode("utf-8")
    src = tmp_path / "qualified.xlf"
    src.write_bytes(raw)
    job_id = xliff_io.import_file(str(src))["job_id"]
    core.save_translation_edit(job_id, 0, "您好")
    out = tmp_path / "qualified-out.xlf"
    out.write_bytes(b"keep-existing")
    with pytest.raises(ValueError, match="state-qualifier"):
        xliff_io.export_file(job_id, str(out), write_targets=True)
    assert out.read_bytes() == b"keep-existing"


SYNTHETIC_XLIFF20 = '''<?xml version="1.0" encoding="UTF-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.0"
       srcLang="en" trgLang="zh-CN">
  <file id="one" original="one.docx">
    <notes><note>file-level note</note></notes>
    <unit id="locked" translate="no">
      <segment id="s1"><source>Do not touch</source><target>不要动</target></segment>
    </unit>
    <unit id="u">
      <segment id="s1" state="translated">
        <source>Visit <ph id="1" dataRef="d1"/> now.</source>
        <target>访问 <ph id="1" dataRef="d1"/> 现在。</target>
      </segment>
      <segment id="s2" state="reviewed"><source>Second.</source><target>第二。</target></segment>
      <segment id="s3" state="initial"><source>Third.</source></segment>
      <segment id="s4"><source>Fourth.</source></segment>
      <segment id="s5"><source>Fifth.</source></segment>
    </unit>
  </file>
  <file id="two" original="two.docx">
    <skeleton><foo:data xmlns:foo="urn:example:foo">payload</foo:data></skeleton>
    <unit id="v">
      <segment id="s1"><source>Other file.</source><target>另一个文件。</target></segment>
    </unit>
  </file>
</xliff>
'''.encode("utf-8")


def test_xliff20_public_import_edit_export_and_reimport(outputs, tmp_path):
    src_path = tmp_path / "two-files.xlf"
    src_path.write_bytes(SYNTHETIC_XLIFF20)

    imported = xliff_io.import_file(str(src_path))
    assert imported["created"] is True
    assert imported["dialect"] == "xliff20"
    assert imported["roundtrip"] is True
    job_id = imported["job_id"]
    state = core.load_job_state(job_id)
    assert len(state["pairs"]) == 7
    assert state["pairs"][0]["readonly"] is True
    assert xliff_io.can_write_targets(state, job_id) is True

    unchanged = tmp_path / "unchanged.xlf"
    assert core.export_xliff_task(job_id, unchanged)["changed_count"] == 0
    assert unchanged.read_bytes() == SYNTHETIC_XLIFF20

    unchanged_write = tmp_path / "unchanged-write.xlf"
    noop_write = core.export_xliff_task(job_id, unchanged_write, write_targets=True)
    assert noop_write["changed_count"] == 0
    assert noop_write["verification"]["ok"] is True
    assert noop_write["verification"]["unexpected"] == []
    assert verify_roundtrip_xliff(
        SYNTHETIC_XLIFF20, unchanged_write.read_bytes())["ok"] is True

    # Five TUs edited; the first keeps its inline placeholder.  The already
    # reviewed segment is left untouched and the initial one is explicitly
    # promoted to reviewed in the same export.
    core.save_translation_edit(job_id, 1, "访问 ⟦1⟧ 现在改。")
    core.save_translation_edit(job_id, 3, "第三译好了。")
    core.save_translation_edit(job_id, 4, "第四译好了。")
    core.save_translation_edit(job_id, 5, "第五译好了。")
    core.save_translation_edit(job_id, 6, "其他文件译好了。")
    changed_state = core.load_job_state(job_id)
    changed_state["pairs"][3]["reviewed"] = True
    core.save_job_state(job_id, changed_state)

    out = tmp_path / "translated.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["changed_count"] == 5
    assert result["verification"]["ok"] is True
    assert result["verification"]["unexpected"] == []
    out_bytes = out.read_bytes()
    assert b"<target>\xe4\xb8\x8d\xe8\xa6\x81\xe5\x8a\xa8</target>" in out_bytes
    assert b"file-level note" in out_bytes and b"payload" in out_bytes
    assert b'<segment id="s2" state="reviewed">' in out_bytes
    assert b'<segment id="s3" state="reviewed">' in out_bytes

    reopened = xliff_io.import_file(str(out))
    re_state = core.load_job_state(reopened["job_id"])
    assert [pair["xliff_instance_id"] for pair in re_state["pairs"]] == \
        [pair["xliff_instance_id"] for pair in state["pairs"]]
    assert [pair["target"] for pair in re_state["pairs"]] == [
        "不要动", "访问 ⟦1⟧ 现在改。", "第二。",
        "第三译好了。", "第四译好了。", "第五译好了。", "其他文件译好了。",
    ]
    assert re_state["pairs"][0]["readonly"] is True
    assert re_state["pairs"][1]["reviewed"] is False
    assert re_state["pairs"][2]["reviewed"] is True
    assert re_state["pairs"][3]["reviewed"] is True
    assert re_state["pairs"][4]["reviewed"] is False


def test_xliff20_tag_qa_refusal_leaves_destination_untouched(outputs, tmp_path):
    src_path = tmp_path / "inline.xlf"
    src_path.write_bytes(SYNTHETIC_XLIFF20)
    job_id = xliff_io.import_file(str(src_path))["job_id"]
    core.save_translation_edit(job_id, 1, "没有占位符")
    out = tmp_path / "keep.xlf"
    out.write_bytes(b"existing")
    with pytest.raises(ValueError, match="占位符"):
        xliff_io.export_file(job_id, str(out), write_targets=True)
    assert out.read_bytes() == b"existing"


FIXTURE20 = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "xliff20"


def test_xliff20_fixture_public_noop_export_and_reopen(outputs, tmp_path):
    """The checked-in 2.0 fixture also flows through the public task route."""
    source = (FIXTURE20 / "mixed-inline-notes.xliff").read_bytes()
    src_path = tmp_path / "mixed-inline-notes.xlf"
    src_path.write_bytes(source)

    imported = xliff_io.import_file(str(src_path))
    assert imported["created"] is True
    assert imported["dialect"] == "xliff20"
    assert imported["roundtrip"] is True
    job_id = imported["job_id"]
    state = core.load_job_state(job_id)
    assert len(state["pairs"]) == 9
    assert state["pairs"][0]["readonly"] is True
    assert state["pairs"][7]["readonly"] is True

    no_write = tmp_path / "no-write.xlf"
    assert core.export_xliff_task(job_id, no_write)["changed_count"] == 0
    assert no_write.read_bytes() == source
    assert xliff_io.import_file(str(no_write))["created"] is False

    noop_write = tmp_path / "noop-write.xlf"
    result = core.export_xliff_task(job_id, noop_write, write_targets=True)
    assert result["changed_count"] == 0
    assert result["verification"]["ok"] is True
    assert result["verification"]["unexpected"] == []
    reopened = xliff_io.import_file(str(noop_write))
    assert [pair["xliff_instance_id"] for pair in
            core.load_job_state(reopened["job_id"])["pairs"]] == \
        [pair["xliff_instance_id"] for pair in state["pairs"]]


def test_xliff20_fixture_locked_segment_edit_is_refused(outputs, tmp_path):
    source = (FIXTURE20 / "mixed-inline-notes.xliff").read_bytes()
    src_path = tmp_path / "locked.xlf"
    src_path.write_bytes(source)
    job_id = xliff_io.import_file(str(src_path))["job_id"]
    state = core.load_job_state(job_id)
    state["pairs"][0]["target"] = "恶意覆盖"
    core.save_job_state(job_id, state)
    out = tmp_path / "out.xlf"
    out.write_bytes(b"keep-existing")
    with pytest.raises(ValueError, match="锁定段"):
        core.export_xliff_task(job_id, out, write_targets=True)
    assert out.read_bytes() == b"keep-existing"


def test_xliff20_fixture_unsafe_node_is_refused_through_public_import(
    outputs, tmp_path,
):
    source = (FIXTURE20 / "reject-unknown-namespace.xliff").read_bytes()
    src_path = tmp_path / "unsafe.xlf"
    src_path.write_bytes(source)
    with pytest.raises(ValueError) as excinfo:
        xliff_io.import_file(str(src_path))
    text = str(excinfo.value)
    assert "未知命名空间" in text and "第 6 行" in text
    # Refusal happens before a task directory is created.
    assert not (tmp_path / "outputs").exists()


EMPTY_SOURCE_20 = """<?xml version="1.0" encoding="utf-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.0"
       srcLang="en" trgLang="zh-CN">
  <file id="empty" original="empty.docx">
    <unit id="u">
      <segment id="empty"><source></source><target>旧空段</target></segment>
      <segment id="spaces"><source>   </source><target>旧空白段</target></segment>
      <segment id="inline"><source><ph id="p" dataRef="d"/></source>
        <target><ph id="p" dataRef="d"/>旧占位段</target></segment>
    </unit>
  </file>
</xliff>
""".encode("utf-8")


def test_xliff20_empty_whitespace_and_inline_only_segments_are_task_rows(
    outputs, tmp_path,
):
    """B1: every 2.0 segment stays a row, like the 1.2 kernel path."""
    src_path = tmp_path / "empty-source.xlf"
    src_path.write_bytes(EMPTY_SOURCE_20)
    imported = xliff_io.import_file(str(src_path))
    assert imported["created"] is True
    job_id = imported["job_id"]
    state = core.load_job_state(job_id)
    assert len(state["pairs"]) == 3
    assert state["paras"] == ["", "   ", "⟦1⟧"]
    assert [pair["xliff_instance_id"] for pair in state["pairs"]] == [
        "empty::u#empty", "empty::u#spaces", "empty::u#inline",
    ]
    assert len(state["xliff"]["report"]["accepted"]) == 3

    noop = tmp_path / "noop.xlf"
    noop_result = core.export_xliff_task(job_id, noop, write_targets=True)
    assert noop_result["changed_count"] == 0
    assert noop_result["verification"]["ok"] is True
    assert noop_result["verification"]["unexpected"] == []
    from lxml import etree

    ns = "{urn:oasis:names:tc:xliff:document:2.0}"
    noop_root = etree.fromstring(noop.read_bytes())
    assert [source.text for source in noop_root.iter(ns + "source")] == [
        None, "   ", None,
    ]

    core.save_translation_edit(job_id, 0, "空段译文")
    core.save_translation_edit(job_id, 1, "空白段译文")
    core.save_translation_edit(job_id, 2, "⟦1⟧占位译文")
    out = tmp_path / "filled.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["changed_count"] == 3
    assert result["verification"]["ok"] is True
    assert result["verification"]["unexpected"] == []
    text = out.read_text(encoding="utf-8")
    assert "空段译文" in text and "空白段译文" in text and "占位译文" in text
    assert '<ph id="p" dataRef="d"/>' in text

    reopened = xliff_io.import_file(str(out))
    re_state = core.load_job_state(reopened["job_id"])
    assert [pair["source"] for pair in re_state["pairs"]] == ["", "   ", "⟦1⟧"]
    assert [pair["target"] for pair in re_state["pairs"]] == [
        "空段译文", "空白段译文", "⟦1⟧占位译文",
    ]


_LEGACY_BODY = (
    '<trans-unit id="empty"><source></source><target>old</target></trans-unit>'
    '<trans-unit id="spaces"><source>   </source><target>old2</target></trans-unit>'
    '<trans-unit id="inline"><source><ph id="1"/></source>'
    '<target><ph id="1"/>old3</target></trans-unit>'
    '<trans-unit id="normal"><source>Hello</source><target>Bonjour</target></trans-unit>'
)


def _legacy_doc(root_attrs: str = "") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"'
        f'{root_attrs}>'
        '<file original="legacy.docx" source-language="en" target-language="fr" '
        'datatype="plaintext">'
        f'<body>{_LEGACY_BODY}</body></file></xliff>'
    ).encode("utf-8")


@pytest.mark.parametrize(
    "label,root_attrs,dialect",
    [
        ("xliff12", "", "xliff12"),
        ("mqxliff", f' xmlns:mq="{MQ_NS}"', "mqxliff"),
        ("sdlxliff", f' xmlns:sdl="{SDL_NS}" sdl:version="1.0"', "sdlxliff"),
    ],
)
def test_legacy_nonempty_pair_tasks_still_export(
    outputs, tmp_path, label, root_attrs, dialect,
):
    """B3: tasks created by older builds only stored non-empty pairs."""
    src_path = tmp_path / f"legacy-{label}.xlf"
    src_path.write_bytes(_legacy_doc(root_attrs))
    imported = xliff_io.import_file(str(src_path), roundtrip=True)
    assert imported["dialect"] == dialect
    state = core.load_job_state(imported["job_id"])
    # Historical pair policy: the three empty/whitespace/inline-only units are
    # not task rows, exactly like the old build that created such a task.
    assert [pair["xliff_instance_id"] for pair in state["pairs"]] == [
        "legacy.docx::normal",
    ]

    core.save_translation_edit(imported["job_id"], 0, "Changed")
    out = tmp_path / f"legacy-{label}-out.xlf"
    result = core.export_xliff_task(
        imported["job_id"], out, write_targets=True)
    assert result["changed_count"] == 1
    assert result["verification"]["ok"] is True
    assert result["verification"]["unexpected"] == []
    from lxml import etree

    ns = "{urn:oasis:names:tc:xliff:document:1.2}"
    root = etree.fromstring(out.read_bytes())
    sources = [element.text for element in root.iter(ns + "source")]
    targets = [element.text for element in root.iter(ns + "target")]
    assert sources == [None, "   ", None, "Hello"]
    assert targets[:2] == ["old", "old2"]
    assert targets[3] == "Changed"
    assert "old3" in out.read_text(encoding="utf-8")


def test_xliff20_missing_trglang_requires_explicit_target(outputs, tmp_path):
    source = (FIXTURE20 / "reject-missing-trglang.xliff").read_bytes()
    src_path = tmp_path / "missing-trglang.xlf"
    src_path.write_bytes(source)
    with pytest.raises(ValueError, match="trgLang"):
        xliff_io.import_file(str(src_path))

    imported = core.import_xliff_task(
        src_path.name, source, target_lang="zh-CN")
    assert imported["dialect"] == "xliff20"
    state = core.load_job_state(imported["job_id"])
    assert state["target_lang"] == "zh-CN"


def test_xliff20_cannot_disable_safe_roundtrip(outputs, tmp_path):
    src_path = tmp_path / "mixed.xlf"
    src_path.write_bytes((FIXTURE20 / "mixed-inline-notes.xliff").read_bytes())
    with pytest.raises(ValueError, match="只支持安全往返"):
        xliff_io.import_file(str(src_path), roundtrip=False)


@pytest.mark.parametrize(
    "label,tu_attrs,target_attrs,g_attrs,expected_attr",
    [
        ("vendor-state", "", 'ext:state="final"', "", "ext:state"),
        ("vendor-approved", 'ext:approved="yes"', "", "", "ext:approved"),
        ("nested-vendor-state", "", "", 'ext:state="final"', "ext:state"),
        ("nested-plain-state", "", "", 'state="final"', "state"),
    ],
)
def test_roundtrip_refuses_namespaced_or_nested_stale_status_attrs(
    outputs, tmp_path, label, tu_attrs, target_attrs, g_attrs, expected_attr,
):
    """CX-126: only bare trans-unit/@approved and target/@state are auto-revoked; extensions must refuse."""
    raw = (
        '<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:ext="urn:vendor:test" version="1.2">'
        '<file original="a" source-language="en" target-language="de" datatype="plaintext"><body>'
        f'<trans-unit id="u" {tu_attrs}><source><g id="1">{label}</g></source>'
        f'<target {target_attrs}><g id="1" {g_attrs}>Alt</g></target></trans-unit>'
        '</body></file></xliff>'
    ).encode("utf-8")
    src = tmp_path / f"{label}.xlf"
    src.write_bytes(raw)
    job_id = xliff_io.import_file(str(src))["job_id"]
    core.save_translation_edit(job_id, 0, "⟦1⟧Neu⟦/1⟧")
    out = tmp_path / f"{label}-out.xlf"
    out.write_bytes(b"keep-existing")
    with pytest.raises(ValueError, match=expected_attr):
        xliff_io.export_file(job_id, str(out), write_targets=True)
    assert out.read_bytes() == b"keep-existing"


XLIFF20_REVIEW = '''<?xml version="1.0" encoding="UTF-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.0"
       srcLang="en" trgLang="fr">
  <file id="review" original="review.txt">
    <unit id="u">
      <segment id="s1" state="reviewed"><source>One.</source><target>Un.</target></segment>
      <segment id="s2" state="reviewed"><source>Two.</source><target>Deux.</target></segment>
      <segment id="s3" state="final"><source>Three.</source><target>Trois.</target></segment>
      <segment id="s4" state="final"><source>Four.</source><target>Quatre.</target></segment>
    </unit>
  </file>
</xliff>
'''.encode("utf-8")


def test_xliff20_public_re_review_keeps_reviewed_and_controls_revert(outputs, tmp_path):
    source = tmp_path / "review.xlf"
    source.write_bytes(XLIFF20_REVIEW)
    job_id = xliff_io.import_file(str(source))["job_id"]

    core.save_translation_edit(job_id, 0, "Une.")
    core.save_translation_edit(job_id, 1, "Deux modifiés.")
    core.save_translation_edit(job_id, 3, "Quatre modifiés.")

    def confirm(saved):
        pair = saved["pairs"][0]
        pair.update(reviewed=True, human_accepted=True,
                    review_status="reviewed_human",
                    accepted_target=pair["target"])
    core.mutate_job_state(job_id, confirm)

    out = tmp_path / "review-out.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["changed_count"] == 3
    assert result["verification"]["ok"] is True
    assert result["verification"]["unexpected"] == []

    from lxml import etree

    ns = "{urn:oasis:names:tc:xliff:document:2.0}"
    root = etree.fromstring(out.read_bytes())
    states = {
        segment.findtext(ns + "source"): segment.get("state") or "initial"
        for segment in root.iter(ns + "segment")
    }
    assert states == {
        "One.": "reviewed",      # edited then explicitly re-confirmed
        "Two.": "translated",    # edited control: confirmation was cleared
        "Three.": "final",       # untouched final keeps its file value
        "Four.": "translated",   # edited final without re-confirmation
    }

    reopened = xliff_io.import_file(str(out))
    re_pairs = core.load_job_state(reopened["job_id"])["pairs"]
    assert [pair["reviewed"] for pair in re_pairs] == [True, False, True, False]
