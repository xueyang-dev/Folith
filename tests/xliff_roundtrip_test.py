"""XLIFF 往返契约测试（slice 1 of #144：XLIFF 1.2 核心）。

本文件自包含：不从其它测试模块 import fixture（回归脚本逐文件独立进程运行）。
覆盖验收标准：no-op 往返结构 diff 为空、修改往返仅白名单差异、导出可重导入
（身份稳定、状态正确）、未知命名空间/损坏节点显式拒绝（含原因与位置）、
locked 段保护、确定性 Tag QA、1000 TU 性能。
"""
from __future__ import annotations

import time

import pytest

from folith.interop.xliff_roundtrip import (
    CONTRACT_VERSION,
    XliffRoundtripError,
    XliffStructureError,
    XliffTagQAError,
    XliffVersionError,
    build_roundtrip_xliff,
    extract_xliff_units,
    inspect_xliff_package,
    structural_diff,
    verify_roundtrip_xliff,
    write_roundtrip_xliff,
)

NS12 = 'xmlns="urn:oasis:names:tc:xliff:document:1.2"'
NS20 = 'xmlns="urn:oasis:names:tc:xliff:document:2.0"'


def _xliff12(body: str, original: str = "demo.docx") -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<xliff {NS12} version="1.2">\n'
        f'<file original="{original}" source-language="en" '
        'target-language="zh-CN" datatype="plaintext">\n'
        '<header><tool tool-id="trados" tool-name="Trados Studio"/></header>\n'
        f'<body>\n{body}\n</body>\n</file>\n</xliff>\n'
    ).encode("utf-8")


def _xliff20(body: str, file_id: str = "f1") -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<xliff {NS20} version="2.0" srcLang="en" trgLang="zh-CN">\n'
        f'<file id="{file_id}" original="demo.docx">\n'
        f'{body}\n</file>\n</xliff>\n'
    ).encode("utf-8")


SIX_TUS_12 = "".join(
    f'<trans-unit id="t{i}"><source>Source sentence number {i}.</source>'
    f'<target state="translated">译文第 {i} 句。</target></trans-unit>'
    for i in range(1, 7)
)


# ---------------------------------------------------------------------------
# 1.2：no-op 往返
# ---------------------------------------------------------------------------

def test_noop_roundtrip_12_has_empty_structural_diff():
    source = _xliff12(SIX_TUS_12)
    units, manifest = extract_xliff_units(source)
    assert manifest["contract"] == CONTRACT_VERSION
    assert manifest["xliff_version"] == "1.2"
    assert manifest["counts"]["units"] == 6
    output, report = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert report["status"] == "complete"
    assert report["modified_units"] == 0
    verification = verify_roundtrip_xliff(source, output)
    assert verification["ok"], verification["unexpected"]
    assert verification["diff_count"] == 0


def test_noop_roundtrip_preserves_notes_and_context_groups():
    source = _xliff12(
        '<trans-unit id="n1"><source>Hello.</source><target>你好。</target>'
        '<note>译者注意：术语见术语库。</note>'
        '<context-group purpose="information"><context context-type="sourcefile">'
        'main.docx</context></context-group></trans-unit>')
    units, manifest = extract_xliff_units(source)
    assert units[0].notes == ["译者注意：术语见术语库。"]
    assert any("context-group" in item for item in manifest["preserved"])
    output, _ = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert structural_diff(source, output) == []


# ---------------------------------------------------------------------------
# 1.2：修改译文往返（≥5 TU）只允许白名单差异
# ---------------------------------------------------------------------------

def test_modified_roundtrip_12_diff_is_whitelist_only():
    source = _xliff12(SIX_TUS_12)
    units, _ = extract_xliff_units(source)
    modified = [u.to_dict() for u in units]
    for i in range(5):  # 修改 ≥5 个 TU
        modified[i]["target"] = f"审校后的第 {i + 1} 句。"
    output, report = write_roundtrip_xliff(source, modified)
    assert report["modified_units"] == 5
    verification = verify_roundtrip_xliff(source, output)
    assert verification["ok"], verification["unexpected"]
    assert verification["whitelisted"]
    # 白名单差异只出现在 target 子树内
    for diff in verification["whitelisted"]:
        assert diff["inside_target"] is True


def test_modified_roundtrip_12_reimport_identity_and_status():
    source = _xliff12(SIX_TUS_12)
    units, _ = extract_xliff_units(source)
    modified = [u.to_dict() for u in units]
    for i in range(5):
        modified[i]["target"] = f"审校后的第 {i + 1} 句。"
        modified[i]["state"] = dict(modified[i]["state"], promote_reviewed=True)
    output, _ = write_roundtrip_xliff(source, modified)

    reimported, manifest = extract_xliff_units(output)
    assert [u.instance_id for u in reimported] == \
        [u.instance_id for u in units]
    # 前 5 段审校确认 → 1.2 approved="yes"；第 6 段保持原状
    for unit in reimported[:5]:
        assert unit.reviewed is True
    assert reimported[5].reviewed is False
    assert manifest["counts"]["units"] == 6


def test_seg_source_12_maps_one_item_per_mid():
    source = _xliff12(
        '<trans-unit id="seg1"><seg-source>'
        '<seg mid="a">First part.</seg><seg mid="b">Second part.</seg>'
        '</seg-source>'
        '<target><mrk mtype="seg" mid="a">第一部分。</mrk>'
        '<mrk mtype="seg" mid="b">第二部分。</mrk></target></trans-unit>')
    units, _ = extract_xliff_units(source)
    assert [u.instance_id for u in units] == ["demo.docx::seg1#a", "demo.docx::seg1#b"]
    assert units[0].target == "第一部分。"
    output, _ = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert structural_diff(source, output) == []


# ---------------------------------------------------------------------------
# locked 段保护
# ---------------------------------------------------------------------------

def test_locked_units_are_never_written():
    source = _xliff12(
        '<trans-unit id="keep" translate="no"><source>Do not touch</source>'
        '<target>保持原样</target></trans-unit>'
        + SIX_TUS_12)
    units, manifest = extract_xliff_units(source)
    assert manifest["counts"]["locked"] == 1
    modified = [u.to_dict() for u in units]
    modified[0]["target"] = "恶意覆盖 locked 段"  # 必须被忽略
    modified[1]["target"] = "正常修改的第一句。"
    output, report = write_roundtrip_xliff(source, modified)
    assert report["locked_units"] == 1
    assert report["modified_units"] == 1
    assert "保持原样" in output.decode("utf-8")
    assert "恶意覆盖" not in output.decode("utf-8")


# ---------------------------------------------------------------------------
# inline 标签：占位符 + 负载保全 + 确定性 Tag QA
# ---------------------------------------------------------------------------

INLINE_12 = (
    '<trans-unit id="i1"><source>Click <bpt id="1">&lt;b&gt;</bpt>here'
    '<ept id="1">&lt;/b&gt;</ept> and press <ph id="2">%s</ph>.</source>'
    '<target state="translated">点击 <bpt id="1">&lt;b&gt;</bpt>这里'
    '<ept id="1">&lt;/b&gt;</ept>并按 <ph id="2">%s</ph>。</target></trans-unit>')


def test_inline_tags_payload_preserved_and_movable():
    source = _xliff12(INLINE_12)
    units, manifest = extract_xliff_units(source)
    assert units[0].source == "Click ⟦1⟧here⟦/1⟧ and press ⟦2⟧."
    assert manifest["counts"]["with_inline"] == 1
    # 译文允许调序：占位符顺序可以移动，负载原样回填
    modified = units[0].to_dict()
    modified["target"] = "⟦2⟧ 键与 ⟦1⟧这里⟦/1⟧。"
    output, report = write_roundtrip_xliff(source, [modified])
    assert report["modified_units"] == 1
    text = output.decode("utf-8")
    # 负载保全：bpt/ept/ph 元素原样出现在译文 target 里
    assert '<bpt id="1">&lt;b&gt;</bpt>' in text
    assert '<ph id="2">%s</ph>' in text
    assert verify_roundtrip_xliff(source, output)["ok"]


def test_tag_qa_missing_placeholder_rejected_with_unit_id():
    source = _xliff12(INLINE_12)
    units, _ = extract_xliff_units(source)
    bad = units[0].to_dict()
    bad["target"] = "点击 这里 并按键。"  # 占位符全丢
    with pytest.raises(XliffTagQAError) as excinfo:
        write_roundtrip_xliff(source, [bad])
    assert "i1" in str(excinfo.value)


def test_tag_qa_extra_placeholder_rejected():
    source = _xliff12(INLINE_12)
    units, _ = extract_xliff_units(source)
    bad = units[0].to_dict()
    bad["target"] = "多出一个 ⟦9⟧。"
    with pytest.raises(XliffTagQAError):
        write_roundtrip_xliff(source, [bad])


def test_tag_qa_cross_nesting_rejected():
    source = _xliff12(
        '<trans-unit id="x1"><source><g id="1">a <g id="2">b</g> c</g></source></trans-unit>')
    units, _ = extract_xliff_units(source)
    assert units[0].source == "⟦1⟧a ⟦2⟧b⟦/2⟧ c⟦/1⟧"
    bad = units[0].to_dict()
    bad["target"] = "⟦1⟧⟦2⟧交叉⟦/1⟧嵌套⟦/2⟧"
    with pytest.raises(XliffTagQAError):
        write_roundtrip_xliff(source, [bad])




def test_unknown_namespace_inline_is_carried_as_is():
    source = _xliff12(
        '<trans-unit id="f1"><source>A <foo:span xmlns:foo="urn:example:foo">'
        'foreign</foo:span> B.</source></trans-unit>')
    units, manifest = extract_xliff_units(source)
    assert units[0].source == "A ⟦1⟧ B."
    assert any("未知命名空间" in item for item in manifest["preserved"])
    output, _ = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert structural_diff(source, output) == []
    # 修改译文：未知命名空间负载原样携带
    modified = units[0].to_dict()
    modified["target"] = "甲 ⟦1⟧ 乙。"
    output2, _ = write_roundtrip_xliff(source, [modified])
    assert '<foo:span xmlns:foo="urn:example:foo">foreign</foo:span>' in \
        output2.decode("utf-8")


# ---------------------------------------------------------------------------
# 显式拒绝（原因 + 位置）
# ---------------------------------------------------------------------------

def test_reject_invalid_xml_with_reason_and_line():
    with pytest.raises(XliffStructureError) as excinfo:
        extract_xliff_units(b"<?xml version='1.0'?><xliff><broken")
    message = str(excinfo.value)
    assert "解析失败" in message


def test_reject_unknown_version():
    with pytest.raises(XliffVersionError):
        extract_xliff_units(
            b"<?xml version='1.0'?><html><body>not xliff</body></html>")


def test_reject_version_attr_mismatch():
    bad = _xliff12("<trans-unit id='1'><source>x</source></trans-unit>").replace(
        b'version="1.2"', b'version="9.9"')
    with pytest.raises(XliffVersionError):
        extract_xliff_units(bad)


def test_reject_trans_unit_without_id():
    source = _xliff12("<trans-unit><source>no id</source></trans-unit>")
    with pytest.raises(XliffStructureError) as excinfo:
        extract_xliff_units(source)
    assert "id" in str(excinfo.value)


def test_reject_unknown_namespace_container_with_location():
    source = _xliff12(
        '<trans-unit id="ok"><source>fine</source></trans-unit>'
        '<evil:node xmlns:evil="urn:evil"/>')
    with pytest.raises(XliffStructureError) as excinfo:
        extract_xliff_units(source)
    message = str(excinfo.value)
    assert "evil:node" in message or "node" in message
    assert "拒绝" in message


def test_reject_unbalanced_native_code_pair():
    source = _xliff12(
        '<trans-unit id="b1"><source>Broken <ept id="1">orphan</ept></source></trans-unit>')
    with pytest.raises(XliffStructureError) as excinfo:
        extract_xliff_units(source)
    assert "ept" in str(excinfo.value)


def test_reject_placeholder_char_in_text():
    source = _xliff12("<trans-unit id='p1'><source>bad ⟦1⟧ char</source></trans-unit>")
    with pytest.raises(XliffStructureError) as excinfo:
        extract_xliff_units(source)
    assert "⟦" in str(excinfo.value)


def test_reject_corrupted_node_reports_location():
    broken = _xliff12(SIX_TUS_12).replace(b"<source>Source sentence number 3.</source>",
                                          b"<source>Source sentence </broken> 3.</source>")
    with pytest.raises(XliffStructureError) as excinfo:
        extract_xliff_units(broken)
    assert "解析失败" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 2.0
# ---------------------------------------------------------------------------

TWO_UNIT_20 = (
    '<unit id="u1" translate="no"><segment><source>Locked</source></segment></unit>'
    '<unit id="u2"><segment id="s1" state="translated">'
    '<source>Visit <ph id="1" dataRef="d1"/> for info.</source>'
    '<target>访问 <ph id="1" dataRef="d1"/> 了解。</target></segment>'
    '<segment id="s2" state="initial"><source>Second part.</source></segment></unit>')








# ---------------------------------------------------------------------------
# 状态路径（与 Folith 任务 state 的对接）
# ---------------------------------------------------------------------------



def test_build_roundtrip_xliff_requires_source():
    with pytest.raises((XliffRoundtripError, ValueError)):
        build_roundtrip_xliff({"pairs": []}, None)


def test_write_rejects_units_missing_from_source():
    source = _xliff12(SIX_TUS_12)
    stranger = {"instance_id": "nowhere::gone", "source": "x", "target": "y"}
    with pytest.raises(Exception) as excinfo:
        write_roundtrip_xliff(source, [stranger])
    assert "nowhere::gone" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 导入分发与任务默认值
# ---------------------------------------------------------------------------







# ---------------------------------------------------------------------------
# 交付配置接线
# ---------------------------------------------------------------------------





# ---------------------------------------------------------------------------
# 性能：1000 TU（C1–C6 的桌面 UI 冻结契约由 Qt 层另行验收，这里锁定引擎耗时）
# ---------------------------------------------------------------------------

def test_1000_units_import_export_within_budget():
    rows = "".join(
        f'<trans-unit id="t{i}"><source>Sentence {i} needs a careful '
        f'translation with <ph id="v{i}"/>&lt;var&gt;.</source></trans-unit>'
        for i in range(1000))
    source = _xliff12(rows, original="big.docx")
    start = time.perf_counter()
    units, manifest = extract_xliff_units(source)
    assert manifest["counts"]["units"] == 1000
    assert manifest["counts"]["with_inline"] == 1000
    mid = time.perf_counter()
    pairs = [{"source": unit.source, "xliff_instance_id": unit.instance_id,
              "xliff_source_hash": unit.source_version,
              "target": f"第 {i} 句译文 ⟦1⟧。" if i % 2 else ""}
             for i, unit in enumerate(units)]
    output, report = write_roundtrip_xliff(source, {"pairs": pairs})
    elapsed = time.perf_counter() - start
    assert report["modified_units"] == 500
    verification = verify_roundtrip_xliff(source, output)
    assert verification["ok"], verification["unexpected"][:3]
    assert elapsed < 10.0, f"1000 TU round trip took {elapsed:.2f}s"
    assert mid - start < 5.0


def test_inspect_manifest_shape():
    units, manifest = extract_xliff_units(_xliff12(SIX_TUS_12))
    manifest2 = inspect_xliff_package(_xliff12(SIX_TUS_12))
    assert manifest2["source_hash"] == manifest["source_hash"]
    assert manifest["supported"] and isinstance(manifest["preserved"], list)
    assert units




def test_source_equal_translation_and_review_only_are_exported():
    source = _xliff12('<trans-unit id="a"><source>Alpha</source><target>Old</target></trans-unit>')
    unit = extract_xliff_units(source)[0][0]
    pair = {"source": unit.source, "xliff_instance_id": unit.instance_id,
            "xliff_source_hash": unit.source_version, "target": "Alpha", "reviewed": True}
    output, report = write_roundtrip_xliff(source, {"pairs": [pair]})
    assert extract_xliff_units(output)[0][0].target == "Alpha"
    assert report["promoted_review_units"] == 1
    pair["target"] = "Old"
    output, report = write_roundtrip_xliff(source, {"pairs": [pair]})
    assert report["modified_units"] == 0
    assert report["promoted_review_units"] == 1
    assert extract_xliff_units(output)[0][0].reviewed
    pair.update(target="", reviewed=False)
    output, report = write_roundtrip_xliff(source, {"pairs": [pair]})
    assert report["modified_units"] == 1
    assert extract_xliff_units(output)[0][0].target == ""


def test_standard_segmented_mrk_is_indexed_and_exported():
    source = _xliff12('<trans-unit id="a"><source>Alpha Beta</source>'
                      '<seg-source><mrk mtype="seg" mid="1">Alpha</mrk>'
                      '<mrk mtype="seg" mid="2">Beta</mrk></seg-source>'
                      '<target><mrk mtype="seg" mid="1">甲</mrk>'
                      '<mrk mtype="seg" mid="2">乙</mrk></target></trans-unit>')
    units, _ = extract_xliff_units(source)
    values = [unit.to_dict() for unit in units]
    values[1]["target"] = "新乙"
    output, _ = write_roundtrip_xliff(source, values)
    assert [unit.target for unit in extract_xliff_units(output)[0]] == ["甲", "新乙"]


def test_xliff_20_is_refused_until_the_2_0_slice():
    """Slice 1 delivers 1.2; 2.0 must fail loudly instead of being half-written."""
    with pytest.raises(XliffVersionError):
        extract_xliff_units(_xliff20("<unit id=\"u1\"><segment><source>a</source></segment></unit>"))


# ---------------------------------------------------------------------------
# CX-105: bx/ex, XML comments, code identity binding, secure parsing
# ---------------------------------------------------------------------------
def test_bx_ex_are_paired_by_rid_and_round_trip():
    body = (
        '<trans-unit id="u1">'
        '<source>A<bx id="1" rid="r1"/>B<ex id="2" rid="r1"/>C</source>'
        '<target state="translated">甲<bx id="1" rid="r1"/>乙<ex id="2" rid="r1"/>丙</target>'
        '</trans-unit>')
    source = _xliff12(body)
    units, manifest = extract_xliff_units(source)
    assert "⟦1⟧" in units[0].source and "⟦/1⟧" in units[0].source
    assert "bx" in manifest["supported"][1] and "ex" in manifest["supported"][1]
    output, report = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert report["untouched_units"] == 1
    assert verify_roundtrip_xliff(source, output)["ok"]

    modified = units[0].to_dict()
    modified["target"] = "甲⟦1⟧乙⟦/1⟧丙丙"
    output, report = write_roundtrip_xliff(source, [modified])
    assert report["modified_units"] == 1
    text = output.decode("utf-8")
    assert '<bx id="1" rid="r1"' in text and '<ex id="2" rid="r1"' in text
    assert verify_roundtrip_xliff(source, output)["ok"]


def test_bx_without_matching_ex_is_rejected():
    source = _xliff12('<trans-unit id="u1"><source>A<bx id="1" rid="r1"/>B</source>'
                      '</trans-unit>')
    with pytest.raises(XliffStructureError):
        extract_xliff_units(source)


def test_xml_comments_never_crash_and_survive_a_round_trip():
    source = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!-- before the root -->\n'
        f'<xliff {NS12} version="1.2">\n'
        '<file original="demo.docx"><body>\n'
        '<!-- body level comment -->\n'
        '<trans-unit id="u1">'
        '<!-- before source -->'
        '<source>A<!-- inline source comment -->B</source>'
        '<target state="translated">甲<!-- inline target comment -->乙</target>'
        '</trans-unit>'
        '</body></file></xliff>\n'
        '<!-- after the root -->\n'
    ).encode("utf-8")
    units, _manifest = extract_xliff_units(source)
    output, _report = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    text = output.decode("utf-8")
    for marker in ("before the root", "after the root", "body level comment",
                   "inline source comment", "inline target comment"):
        assert marker in text, marker
    assert structural_diff(source, output) == []

    modified = units[0].to_dict()
    modified["target"] = "甲改乙乙"
    with pytest.raises(XliffStructureError, match="注释"):
        write_roundtrip_xliff(source, [modified])


def test_target_code_order_is_bound_by_id_not_occurrence():
    body = (
        '<trans-unit id="u1">'
        '<source>A<x id="1"/>B<x id="2"/>C</source>'
        '<target state="translated">甲<x id="2">TWO</x>乙<x id="1">ONE</x>丙</target>'
        '</trans-unit>')
    source = _xliff12(body)
    units, _manifest = extract_xliff_units(source)
    # The target text is renumbered to the source's stable code identity.
    assert units[0].target.count("⟦2⟧") == 1 and units[0].target.count("⟦1⟧") == 1
    modified = units[0].to_dict()
    # Edit one word only; the placeholders keep their target file order (2, 1).
    modified["target"] = "甲改<x id=\"2\">乙乙<x id=\"1\">丙"
    modified["target"] = "甲改⟦2⟧乙乙⟦1⟧丙"
    output, _report = write_roundtrip_xliff(source, [modified])
    text = output.decode("utf-8")
    # Each payload stays attached to its own id; the order in the edited text
    # follows the placeholders, never "first source payload for first target".
    target_text = text[text.index("<target"):]
    first = target_text.index('<x id="2"')
    second = target_text.index('<x id="1"')
    assert first < second, "the edited text asked for the target's 2-then-1 order"
    assert "ONE" in text and "TWO" in text
    assert verify_roundtrip_xliff(source, output)["ok"]


def test_xml_space_preserve_keeps_whitespace_edits():
    body = (
        '<trans-unit id="u1"><source>un</source>'
        '<target xml:space="preserve" state="translated">un</target></trans-unit>')
    source = _xliff12(body)
    units, _manifest = extract_xliff_units(source)
    modified = units[0].to_dict()
    modified["target"] = " un "
    output, report = write_roundtrip_xliff(source, [modified])
    assert report["modified_units"] == 1, "a whitespace-only edit must not be dropped"
    assert 'xml:space="preserve"' in output.decode("utf-8")
    assert "> un </target>" in output.decode("utf-8")


@pytest.mark.parametrize("body", [
    '<!DOCTYPE xliff [<!ENTITY boom "payload">]>\n'
    f'<xliff {NS12} version="1.2"><file original="d"><body>'
    '<trans-unit id="u1"><source>&boom;</source></trans-unit>'
    '</body></file></xliff>',
    '<!DOCTYPE xliff SYSTEM "http://127.0.0.1:1/evil.dtd">\n'
    f'<xliff {NS12} version="1.2"><file original="d"><body>'
    '<trans-unit id="u1"><source>A</source></trans-unit>'
    '</body></file></xliff>',
])
def test_dtd_and_entities_are_rejected(body):
    """Every entry uses an explicit no-DTD/no-entity parser (lxml 4.9 safe)."""
    with pytest.raises(XliffStructureError, match="DOCTYPE|实体"):
        extract_xliff_units(body.encode("utf-8"))


def test_first_target_insert_does_not_flag_an_untouched_note():
    body = ('<trans-unit id="u1"><source>A</source>'
            '<note>keep this note</note></trans-unit>')
    source = _xliff12(body)
    units, _manifest = extract_xliff_units(source)
    unit = units[0].to_dict()
    unit["target"] = "甲"
    output, _report = write_roundtrip_xliff(source, [unit])
    text = output.decode("utf-8")
    assert "keep this note" in text and "<target" in text
    verdict = verify_roundtrip_xliff(source, output)
    assert verdict["ok"], verdict["unexpected"]


def test_large_segmented_tu_writeback_is_not_quadratic():
    """One mid index per TU: 4,000 mrk edits must not rescan per segment."""
    import time

    segments = 4000
    segs = "".join(
        f'<mrk mtype="seg" mid="m{i}">Source sentence {i}.</mrk>'
        for i in range(segments))
    target_segs = "".join(
        f'<mrk mtype="seg" mid="m{i}">译文 {i}</mrk>'
        for i in range(segments))
    body = (f'<trans-unit id="u1"><source>whole</source>'
            f'<seg-source>{segs}</seg-source>'
            f'<target state="translated">{target_segs}</target></trans-unit>')
    source = _xliff12(body)
    units, _manifest = extract_xliff_units(source)
    assert len(units) == segments
    payload = [u.to_dict() for u in units]
    for index, unit in enumerate(payload):
        unit["target"] = f"新译文 {index}"

    started = time.perf_counter()
    output, report = write_roundtrip_xliff(source, payload)
    elapsed = time.perf_counter() - started
    assert report["modified_units"] == segments
    assert output.decode("utf-8").count('mtype="seg"') >= segments
    assert elapsed < 6.0, f"segmented write-back took {elapsed:.2f}s"


# ---------------------------------------------------------------------------
# CX-110: bx/ex without rid, comment mixed-content boundaries, O(N) diff
# ---------------------------------------------------------------------------

def test_bx_ex_without_rid_pair_by_id_nested_and_interleaved():
    nested = _xliff12(
        '<trans-unit id="u1">'
        '<source><bx id="i"/>A<bx id="j"/>B<ex id="j"/>C<ex id="i"/></source>'
        '</trans-unit>')
    units, _ = extract_xliff_units(nested)
    assert units[0].source == "⟦1⟧A⟦2⟧B⟦/2⟧C⟦/1⟧"
    unit = units[0].to_dict()
    unit["target"] = "⟦1⟧甲⟦2⟧乙⟦/2⟧丙⟦/1⟧"
    output, _ = write_roundtrip_xliff(nested, [unit])
    text = output.decode("utf-8")
    assert '<target><bx id="i"/>甲<bx id="j"/>乙<ex id="j"/>丙<ex id="i"/></target>' in text
    assert verify_roundtrip_xliff(nested, output)["ok"]

    interleaved = _xliff12(
        '<trans-unit id="u2">'
        '<source><bx id="i"/>A<bx id="j"/>B<ex id="i"/>C<ex id="j"/></source>'
        '</trans-unit>')
    units2, _ = extract_xliff_units(interleaved)
    assert units2[0].source == "⟦1⟧A⟦2⟧B⟦/1⟧C⟦/2⟧"
    unit2 = units2[0].to_dict()
    unit2["target"] = "⟦1⟧甲⟦2⟧乙⟦/1⟧丙⟦/2⟧"
    output2, _ = write_roundtrip_xliff(interleaved, [unit2])
    text2 = output2.decode("utf-8")
    assert '<target><bx id="i"/>甲<bx id="j"/>乙<ex id="i"/>丙<ex id="j"/></target>' in text2
    assert verify_roundtrip_xliff(interleaved, output2)["ok"]


def test_bx_ex_without_rid_or_id_pair_by_nesting_order():
    source = _xliff12(
        '<trans-unit id="u1">'
        '<source><bx ctype="bold"/><bx ctype="italic"/>X<ex/><ex/></source>'
        '</trans-unit>')
    units, _ = extract_xliff_units(source)
    assert units[0].source == "⟦1⟧⟦2⟧X⟦/2⟧⟦/1⟧"
    output, _ = write_roundtrip_xliff(source, [units[0].to_dict()])
    assert structural_diff(source, output) == []


@pytest.mark.parametrize("snippet", [
    '<bx id="1" rid="r1"/>A<ex id="2" rid="r2"/>',
    '<bx id="1" rid="r1"/>A<ex id="1"/>',
    '<bx id="1"/>A<ex id="2"/>',
    '<ex id="1"/>A<bx id="1"/>',
    '<ex id="1" rid="r1"/>A<bx id="2" rid="r1"/>',
])
def test_bx_ex_mismatched_or_inverted_pairs_are_rejected(snippet):
    source = _xliff12(f'<trans-unit id="u1"><source>{snippet}</source></trans-unit>')
    with pytest.raises(XliffStructureError):
        extract_xliff_units(source)


def test_tag_qa_rejects_close_before_open_on_bx_ex_and_bpt_ept():
    for snippet in (
        '<bx id="1" rid="r1"/>A<ex id="2" rid="r1"/>',
        '<bpt id="1">&lt;b&gt;</bpt>A<ept id="1">&lt;/b&gt;</ept>',
    ):
        source = _xliff12(f'<trans-unit id="u1"><source>{snippet}</source></trans-unit>')
        units, _ = extract_xliff_units(source)
        bad = units[0].to_dict()
        bad["target"] = "⟦/1⟧甲⟦1⟧"
        with pytest.raises(XliffTagQAError):
            write_roundtrip_xliff(source, [bad])


def test_editing_target_with_direct_or_edge_comments_is_refused():
    for target_xml in (
        "Avant<!--keep here-->Après",
        "<!--lead-->Bonjour<!--trail-->",
    ):
        source = _xliff12(
            '<trans-unit id="u0"><source>Plain</source><target>普通</target></trans-unit>'
            f'<trans-unit id="u1"><source>Src</source>'
            f'<target state="translated">{target_xml}</target></trans-unit>')
        units, _ = extract_xliff_units(source)
        noop, _ = write_roundtrip_xliff(source, [u.to_dict() for u in units])
        assert structural_diff(source, noop) == []

        # Edit u0 only (no comments in u0 target): succeeds and keeps u1 comments intact.
        plain_only = [u.to_dict() for u in units]
        plain_only[0]["target"] = "普通已改"
        out_plain, _ = write_roundtrip_xliff(source, plain_only)
        assert target_xml in out_plain.decode("utf-8")
        assert verify_roundtrip_xliff(source, out_plain)["ok"]

        # Editing commented u1 target is refused even when u0 was also edited.
        both = [u.to_dict() for u in units]
        both[0]["target"] = "普通已改"
        both[1]["target"] = "改写译文"
        with pytest.raises(XliffStructureError, match="注释"):
            write_roundtrip_xliff(source, both)


def test_asymmetric_comments_inside_g_preserve_noop_and_refuse_commented_target_edit():
    # Target-only comment inside <g>: no-op succeeds; editing target is refused.
    target_only = _xliff12(
        '<trans-unit id="u1">'
        '<source><g id="1">Avant Après</g></source>'
        '<target state="translated"><g id="1">Avant<!--keep here-->Après</g></target>'
        '</trans-unit>')
    units, _ = extract_xliff_units(target_only)
    noop, _ = write_roundtrip_xliff(target_only, [u.to_dict() for u in units])
    assert structural_diff(target_only, noop) == []

    edited = units[0].to_dict()
    edited["target"] = "⟦1⟧DevantAprès⟦/1⟧"
    with pytest.raises(XliffStructureError, match="注释"):
        write_roundtrip_xliff(target_only, [edited])

    # Source-only comment inside <g>: both no-op and editing target (no comment in target) succeed.
    source_only = _xliff12(
        '<trans-unit id="u2">'
        '<source><g id="1">Avant<!--src note-->Après</g></source>'
        '<target state="translated"><g id="1">甲乙</g></target>'
        '</trans-unit>')
    units2, _ = extract_xliff_units(source_only)
    noop2, _ = write_roundtrip_xliff(source_only, [u.to_dict() for u in units2])
    assert structural_diff(source_only, noop2) == []

    edited2 = units2[0].to_dict()
    edited2["target"] = "⟦1⟧新甲乙⟦/1⟧"
    out2, _ = write_roundtrip_xliff(source_only, [edited2])
    assert "<!--src note-->" in out2.decode("utf-8")
    assert verify_roundtrip_xliff(source_only, out2)["ok"]


def test_comment_between_segmented_target_mrks_roundtrips():
    source = _xliff12(
        '<trans-unit id="s1">'
        '<seg-source><mrk mtype="seg" mid="1">One</mrk>'
        '<mrk mtype="seg" mid="2">Two</mrk></seg-source>'
        '<target><mrk mtype="seg" mid="1">一</mrk><!--between-->'
        '<mrk mtype="seg" mid="2">二</mrk></target>'
        '</trans-unit>')
    units, _ = extract_xliff_units(source)
    edited = [u.to_dict() for u in units]
    edited[0]["target"] = "新甲"
    output, _ = write_roundtrip_xliff(source, edited)
    text = output.decode("utf-8")
    assert "<!--between-->" in text and "新甲" in text
    assert verify_roundtrip_xliff(source, output)["ok"]


def test_structural_diff_detects_reordered_trans_units():
    a = _xliff12(
        '<trans-unit id="t1"><source>One</source></trans-unit>'
        '<trans-unit id="t2"><source>Two</source></trans-unit>')
    b = _xliff12(
        '<trans-unit id="t2"><source>Two</source></trans-unit>'
        '<trans-unit id="t1"><source>One</source></trans-unit>')
    verdict = verify_roundtrip_xliff(a, b)
    assert not verdict["ok"]
    assert any(d["kind"] == "order" for d in verdict["unexpected"])


def test_verify_roundtrip_xliff_is_linear_on_large_segmented_and_flat_docs():
    segments = 4000
    segs = "".join(f'<mrk mtype="seg" mid="m{i}">S{i}</mrk>' for i in range(segments))
    t_segs = "".join(f'<mrk mtype="seg" mid="m{i}">T{i}</mrk>' for i in range(segments))
    seg_src = _xliff12(
        f'<trans-unit id="u1"><source>w</source>'
        f'<seg-source>{segs}</seg-source>'
        f'<target state="translated">{t_segs}</target></trans-unit>')
    units, _ = extract_xliff_units(seg_src)
    payload = [u.to_dict() for u in units]
    for idx, item in enumerate(payload):
        item["target"] = f"N{idx}"
    output, _ = write_roundtrip_xliff(seg_src, payload)
    started = time.perf_counter()
    verdict = verify_roundtrip_xliff(seg_src, output)
    verify_elapsed = time.perf_counter() - started
    assert verdict["ok"]
    assert verify_elapsed < 1.5, f"4k mrk verify took {verify_elapsed:.2f}s"

    flat_rows = "".join(
        f'<trans-unit id="t{i}"><source>Src {i}</source></trans-unit>'
        for i in range(10000))
    flat_src = _xliff12(flat_rows)
    flat_units, _ = extract_xliff_units(flat_src)
    flat_payload = [u.to_dict() for u in flat_units]
    flat_payload[0]["target"] = "译0"
    flat_out, _ = write_roundtrip_xliff(flat_src, flat_payload)
    started = time.perf_counter()
    flat_verdict = verify_roundtrip_xliff(flat_src, flat_out)
    flat_elapsed = time.perf_counter() - started
    assert flat_verdict["ok"]
    assert flat_elapsed < 2.5, f"10k flat verify took {flat_elapsed:.2f}s"


# ---------------------------------------------------------------------------
# CX-122: editing any commented target is explicitly refused; no-op & prolog/epilog kept
# ---------------------------------------------------------------------------

def test_comment_before_closing_native_code_inside_g_noop_ok_edit_refused():
    import lxml.etree as LET

    source = _xliff12(
        '<trans-unit id="u1">'
        '<source><g id="1"><bx id="x" rid="r1"/>Old<ex id="y" rid="r1"/> next</g></source>'
        '<target state="translated"><g id="1"><bx id="x" rid="r1"/>Vieux'
        '<!--stays before close--><ex id="y" rid="r1"/> suite</g></target>'
        '</trans-unit>')
    units, _ = extract_xliff_units(source)
    noop, _ = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert LET.tostring(LET.fromstring(noop), method="c14n", with_comments=True) == \
        LET.tostring(LET.fromstring(source), method="c14n", with_comments=True)

    edited = units[0].to_dict()
    edited["target"] = "⟦1⟧⟦2⟧Une expression⟦/2⟧ suite⟦/1⟧"
    with pytest.raises(XliffStructureError, match="注释"):
        write_roundtrip_xliff(source, [edited])


@pytest.mark.parametrize("orig_target,new_target", [
    ("Alpha<!-- boundary -->Omega", "AlphaNOUVEAUOmega"),
    ("Alpha<!-- boundary -->Omega", "AlphaOmega puis AlphaOmega"),
    ("Gauche<!-- boundary -->Droite", "Droite puis Gauche"),
])
def test_cx122_all_commented_target_edit_counterexamples_are_refused(orig_target, new_target):
    source = _xliff12(
        '<trans-unit id="u0"><source>Uncommented</source><target>未改</target></trans-unit>'
        '<trans-unit id="u1"><source>Src</source>'
        f'<target state="translated">{orig_target}</target></trans-unit>')
    units, _ = extract_xliff_units(source)
    noop, _ = write_roundtrip_xliff(source, [u.to_dict() for u in units])
    assert structural_diff(source, noop) == []

    payload = [u.to_dict() for u in units]
    payload[0]["target"] = "已改"
    payload[1]["target"] = new_target
    with pytest.raises(XliffStructureError, match="注释"):
        write_roundtrip_xliff(source, payload)


def test_document_prolog_and_epilog_comments_are_compared_separately():
    a = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!--doc-comment-->\n'
        f'<xliff {NS12} version="1.2">'
        '<file original="d"><body><trans-unit id="1"><source>A</source></trans-unit></body></file>'
        '</xliff>\n'
    ).encode("utf-8")
    b = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<xliff {NS12} version="1.2">'
        '<file original="d"><body><trans-unit id="1"><source>A</source></trans-unit></body></file>'
        '</xliff>\n'
        '<!--doc-comment-->\n'
    ).encode("utf-8")
    verdict = verify_roundtrip_xliff(a, b)
    assert not verdict["ok"]
    assert len(verdict["unexpected"]) == 2


def test_clearing_or_editing_target_with_comment_inside_inline_payload_is_refused():
    """CX-124: comment inside <bpt>/<ept> payload survives no-op and refuses clearing/editing."""
    raw = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<xliff {NS12} version="1.2"><file original="f"><body>'
        '<trans-unit id="1">'
        '<source><bpt id="x">&lt;b&gt;</bpt>Word<ept id="x">&lt;/b&gt;</ept></source>'
        '<target><bpt id="x">&lt;b&gt;<!--preserve payload note--></bpt>Mot<ept id="x">&lt;/b&gt;</ept></target>'
        '</trans-unit></body></file></xliff>\n'
    ).encode("utf-8")
    units, _ = extract_xliff_units(raw)
    assert units[0].target_anchors

    noop_out, _ = write_roundtrip_xliff(raw, units)
    assert b"<!--preserve payload note-->" in noop_out
    assert verify_roundtrip_xliff(raw, noop_out)["ok"]

    unit_cls = type(units[0])
    cleared = [unit_cls.from_dict(units[0].to_dict())]
    cleared[0].target = ""
    with pytest.raises(XliffStructureError, match="注释"):
        write_roundtrip_xliff(raw, cleared)

    edited = [unit_cls.from_dict(units[0].to_dict())]
    edited[0].target = "⟦1⟧Autre⟦/1⟧"
    with pytest.raises(XliffStructureError, match="注释"):
        write_roundtrip_xliff(raw, edited)


def test_edited_target_revokes_stale_approval_and_state_for_both_apis():
    source = _xliff12(
        '<trans-unit id="u1" approved="yes"><source>Hello</source>'
        '<target state="final">你好</target></trans-unit>'
        '<trans-unit id="u2" approved="yes"><source>Keep</source>'
        '<target state="signed-off">保留</target></trans-unit>'
    )
    units, manifest = extract_xliff_units(source)
    assert units[0].reviewed is True

    # Stale reviewed=True in state or unit list must still revoke approval when target changes.
    state = {
        "pairs": [
            {
                "xliff_instance_id": units[0].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": units[0].source,
                "target": "您好",
                "reviewed": True,
            },
            {
                "xliff_instance_id": units[1].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": units[1].source,
                "target": units[1].target,
                "reviewed": True,
            },
        ]
    }
    out_state, report_state = write_roundtrip_xliff(source, state)
    assert verify_roundtrip_xliff(source, out_state, report=report_state)["ok"] is True
    re_state, _ = extract_xliff_units(out_state)
    assert re_state[0].reviewed is False
    assert re_state[0].state["approved"] is False
    assert re_state[0].state["target_state"] == "needs-review-translation"
    assert re_state[1].reviewed is True
    assert re_state[1].state["approved"] is True
    assert re_state[1].state["target_state"] == "signed-off"

    edited_units = [type(units[0]).from_dict(u.to_dict()) for u in units]
    edited_units[0].target = ""
    out_list, report_list = write_roundtrip_xliff(source, edited_units)
    assert verify_roundtrip_xliff(source, out_list, report=report_list)["ok"] is True
    re_list, _ = extract_xliff_units(out_list)
    assert re_list[0].reviewed is False
    assert re_list[0].state["approved"] is False
    assert re_list[0].state["target_state"] == "needs-review-translation"

    # Namespaced/inline unmapped status attributes must still be refused by public API before output.
    ext_source = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:ext="urn:vendor:test" version="1.2">'
        '<file original="demo.docx"><body>'
        '<trans-unit id="u1" ext:approved="yes"><source>Hello</source>'
        '<target ext:state="final">你好</target></trans-unit>'
        '</body></file></xliff>'
    ).encode("utf-8")
    ext_units, _ = extract_xliff_units(ext_source)
    ext_units[0].target = "您好"
    with pytest.raises(XliffStructureError, match="未映射状态属性"):
        write_roundtrip_xliff(ext_source, ext_units)
