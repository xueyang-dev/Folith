"""Slice B Gate B tests for #146: MQXLIFF constrained write-back, status downgrade, and refusal gates."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from lxml import etree as LET
import pytest

import core
from folith.interop.mqxliff import MQ_NS
from folith.interop.xliff_roundtrip import (
    XliffStructureError,
    build_roundtrip_xliff,
    extract_xliff_units,
    verify_roundtrip_xliff,
    write_roundtrip_xliff,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "mqxliff"

SAMPLE_FILES = (
    "document.mqxliff",
    "locked.mqxliff",
    "mt.mqxliff",
    "pe.mqxliff",
    "translation_status.mqxliff",
)


def _mq_doc(
    body_xml: str,
    *,
    header_extra: str = "",
    root_attrs: str = f'xmlns:mq="{MQ_NS}"',
    file_attrs: str = "",
) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" {root_attrs}>'
        f'<file original="sample.docx" source-language="en" target-language="ja" datatype="plaintext" {file_attrs}>'
        f'<header>{header_extra}</header>'
        f'<body>{body_xml}</body>'
        '</file></xliff>'
    ).encode("utf-8")


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_mit_mqxliff_fixtures_edited_roundtrip_gate_b(filename):
    """Gate B: editing an unlocked segment in every MIT fixture yields whitelist-only diffs and stable re-import."""
    source_bytes = (FIXTURES / filename).read_bytes()
    units, manifest = extract_xliff_units(source_bytes)
    assert manifest["dialect"] == "mqxliff"

    edited = deepcopy(units)
    candidate = next(
        u for u in edited
        if u.source_plain.strip() and not u.locked and not u.target_anchors
    )
    new_target = (candidate.target or candidate.source) + " [GateB]"
    candidate.target = new_target

    output_bytes, report = write_roundtrip_xliff(source_bytes, edited)
    check = verify_roundtrip_xliff(source_bytes, output_bytes, report=report)
    assert check["ok"] is True, f"{filename} unexpected diffs: {check['unexpected']}"
    assert report["modified_units"] == 1
    assert check["whitelisted"]

    reimported, re_manifest = extract_xliff_units(output_bytes)
    assert re_manifest["dialect"] == "mqxliff"
    assert [u.instance_id for u in reimported] == [u.instance_id for u in units]
    re_target = next(u for u in reimported if u.instance_id == candidate.instance_id)
    assert re_target.target == new_target
    assert re_target.reviewed is False
    if candidate.state.get("mq_status"):
        assert re_target.state.get("mq_status") == "PartiallyEdited"
    assert re_target.state.get("mq_proofread") is False


def test_mq_status_bidirectional_mapping_downgrade_and_review_preservation():
    """Verify NotStarted/PartiallyEdited/MT/PreTranslated/ManuallyConfirmed/Reviewer1Confirmed/Proofread rules."""
    xml = _mq_doc(
        '<trans-unit id="1" mq:status="NotStarted"><source>One</source><target/></trans-unit>'
        '<trans-unit id="2" mq:status="MachineTranslated"><source>Two</source><target>Ni</target></trans-unit>'
        '<trans-unit id="3" mq:status="PreTranslated"><source>Three</source><target>San</target></trans-unit>'
        '<trans-unit id="4" mq:status="ManuallyConfirmed"><source>Four</source><target>Yon</target></trans-unit>'
        '<trans-unit id="5" mq:status="Reviewer1Confirmed"><source>Five</source><target>Go</target></trans-unit>'
        '<trans-unit id="6" mq:status="Proofread" mq:segmentproofread="segmentproofread">'
        '<source>Six</source><target>Roku</target></trans-unit>'
        '<trans-unit id="7" mq:status="Reviewer1Confirmed"><source>Seven</source><target>Nana</target></trans-unit>'
        '<trans-unit id="8" mq:status="Proofread" mq:segmentproofread="segmentproofread">'
        '<source>Eight</source><target>Hachi</target></trans-unit>'
        '<trans-unit id="9"><source>Nine</source><target>Kyuu</target></trans-unit>'
    )
    units, manifest = extract_xliff_units(xml)
    by_id = {u.source_anchor["unit_id"]: u for u in units}
    assert by_id["1"].reviewed is False
    assert by_id["2"].reviewed is False
    assert by_id["3"].reviewed is False
    assert by_id["4"].reviewed is True
    assert by_id["5"].reviewed is True
    assert by_id["6"].reviewed is True and by_id["6"].state["mq_proofread"] is True

    # 1: edit + promote -> ManuallyConfirmed
    # 2: untouched MachineTranslated -> stays MachineTranslated
    # 3: edit without promote -> PartiallyEdited
    # 4: edit ManuallyConfirmed (even with reviewed=True in state) -> demoted to PartiallyEdited
    # 5: untouched Reviewer1Confirmed -> preserved without downgrade
    # 6: untouched Proofread -> preserved with mq:segmentproofread
    # 7: edit Reviewer1Confirmed -> demoted to PartiallyEdited
    # 8: clear Proofread target -> demoted to NotStarted & mq:segmentproofread stripped
    # 9: edit unit with omitted mq:status -> mq:status remains omitted
    edits = {
        "1": ("Ichi", True),
        "2": ("Ni", False),
        "3": ("San edited", False),
        "4": ("Yon edited", True),
        "5": ("Go", True),
        "6": ("Roku", True),
        "7": ("Nana edited", True),
        "8": ("", False),
        "9": ("Kyuu edited", False),
    }
    state = {
        "pairs": [
            {
                "xliff_instance_id": u.instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": u.source,
                "target": edits[u.source_anchor["unit_id"]][0],
                "reviewed": edits[u.source_anchor["unit_id"]][1],
            }
            for u in units
        ]
    }
    out, report = build_roundtrip_xliff(state, xml)
    check = verify_roundtrip_xliff(xml, out, report=report)
    assert check["ok"] is True, check["unexpected"]

    re_units, _ = extract_xliff_units(out)
    re_by_id = {u.source_anchor["unit_id"]: u for u in re_units}
    assert re_by_id["1"].state["mq_status"] == "ManuallyConfirmed" and re_by_id["1"].reviewed is True
    assert re_by_id["2"].state["mq_status"] == "MachineTranslated" and re_by_id["2"].reviewed is False
    assert re_by_id["3"].state["mq_status"] == "PartiallyEdited" and re_by_id["3"].reviewed is False
    assert re_by_id["4"].state["mq_status"] == "PartiallyEdited" and re_by_id["4"].reviewed is False
    assert re_by_id["5"].state["mq_status"] == "Reviewer1Confirmed" and re_by_id["5"].reviewed is True
    assert re_by_id["6"].state["mq_status"] == "Proofread" and re_by_id["6"].state["mq_proofread"] is True
    assert re_by_id["7"].state["mq_status"] == "PartiallyEdited" and re_by_id["7"].reviewed is False
    assert re_by_id["8"].state["mq_status"] == "NotStarted" and re_by_id["8"].state["mq_proofread"] is False
    assert "mq_status" not in re_by_id["9"].state and re_by_id["9"].reviewed is False

    # Verify raw XML stripped mq:segmentproofread on unit 8 and kept it on unit 6.
    root = LET.fromstring(out)
    tus = {tu.get("id"): tu for tu in root.iter("{urn:oasis:names:tc:xliff:document:1.2}trans-unit")}
    assert tus["6"].get(f"{{{MQ_NS}}}segmentproofread") == "segmentproofread"
    assert tus["8"].get(f"{{{MQ_NS}}}segmentproofread") is None


def test_dual_comments_history_and_warnings_survive_edited_roundtrip():
    """Gate B: editing a segment with <note> + <mq:comments>, <mq:minorversions>, and <mq:warnings40> preserves all metadata."""
    source_bytes = (FIXTURES / "document.mqxliff").read_bytes()
    units, _ = extract_xliff_units(source_bytes)
    edited = deepcopy(units)
    target_unit = next(u for u in edited if not u.locked and u.source_plain.strip())
    target_unit.target = target_unit.target + " [Meta]"

    out, report = write_roundtrip_xliff(source_bytes, edited)
    check = verify_roundtrip_xliff(source_bytes, out, report=report)
    assert check["ok"] is True, check["unexpected"]

    before_root = LET.fromstring(source_bytes)
    after_root = LET.fromstring(out)
    for local in ("historical-unit", "insertedmatch", "warnings40", "errorwarning", "details", "comments", "comment"):
        q = f"{{{MQ_NS}}}{local}"
        assert len(list(before_root.iter(q))) == len(list(after_root.iter(q))), local
    assert len(list(before_root.iter("{urn:oasis:names:tc:xliff:document:1.2}note"))) == len(
        list(after_root.iter("{urn:oasis:names:tc:xliff:document:1.2}note"))
    )


def test_locked_mqxliff_segments_cannot_be_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    source_bytes = (FIXTURES / "locked.mqxliff").read_bytes()
    imported = core.import_xliff_task("locked.mqxliff", source_bytes)
    assert imported["roundtrip"] is True
    state = core.load_job_state(imported["job_id"])
    locked_pair = next(p for p in state["pairs"] if p.get("readonly"))
    locked_pair["target"] = "Attempted overwrite"
    core.save_job_state(imported["job_id"], state)
    with pytest.raises(ValueError, match="锁定段"):
        core.export_xliff_task(imported["job_id"], tmp_path / "locked-out.mqxliff", write_targets=True)


def test_mixed_unmapped_status_attrs_refused_on_both_public_and_task_paths(tmp_path, monkeypatch):
    """Gate B (mirroring #803): unmapped approved/state/state-qualifier/foreign status refused before output."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    cases = [
        ("tu_approved", '<trans-unit id="1" approved="yes" mq:status="ManuallyConfirmed"><source>Hi</source><target>Yo</target></trans-unit>'),
        ("target_state", '<trans-unit id="1" mq:status="ManuallyConfirmed"><source>Hi</source><target state="final">Yo</target></trans-unit>'),
        ("target_qualifier", '<trans-unit id="1" mq:status="ManuallyConfirmed"><source>Hi</source><target state-qualifier="exact-match">Yo</target></trans-unit>'),
        ("inline_state", '<trans-unit id="1" mq:status="ManuallyConfirmed"><source>Hi <g id="1">x</g></source><target>Yo <g id="1" state="final">x</g></target></trans-unit>'),
        ("foreign_status", '<trans-unit id="1" ext:status="approved" mq:status="ManuallyConfirmed"><source>Hi</source><target>Yo</target></trans-unit>'),
    ]
    for label, tu_xml in cases:
        xml = _mq_doc(
            tu_xml,
            root_attrs=f'xmlns:mq="{MQ_NS}" xmlns:ext="urn:example:ext"',
        )
        units, _ = extract_xliff_units(xml)
        edited = deepcopy(units)
        edited[0].target = edited[0].target + "!"
        with pytest.raises(XliffStructureError, match="混合状态"):
            write_roundtrip_xliff(xml, edited)

        imported = core.import_xliff_task(f"{label}.mqxliff", xml)
        assert imported["roundtrip"] is True
        st = core.load_job_state(imported["job_id"])
        st["pairs"][0]["target"] = st["pairs"][0]["target"] + "!"
        core.save_job_state(imported["job_id"], st)
        with pytest.raises(ValueError, match="状态属性"):
            core.export_xliff_task(imported["job_id"], tmp_path / f"{label}-out.mqxliff", write_targets=True)


def test_file_level_mq_xmlns_and_custom_prefix_end_to_end(tmp_path, monkeypatch):
    """<file>-level xmlns:m='MQXliff' works through import_xliff_task + export_xliff_task."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    xml = _mq_doc(
        '<trans-unit id="1" m:status="Proofread" m:segmentproofread="segmentproofread">'
        '<source>Hello</source><target>Old</target></trans-unit>',
        root_attrs="",
        file_attrs=f'xmlns:m="{MQ_NS}"',
    )
    imported = core.import_xliff_task("custom.mqxliff", xml)
    assert imported["dialect"] == "mqxliff"
    assert imported["roundtrip"] is True
    st = core.load_job_state(imported["job_id"])
    st["pairs"][0]["target"] = "New"
    core.save_job_state(imported["job_id"], st)

    out = tmp_path / "custom-out.mqxliff"
    res = core.export_xliff_task(imported["job_id"], out, write_targets=True)
    assert res["verification"]["ok"] is True
    assert res["changed_count"] == 1
    re_units, re_manifest = extract_xliff_units(out.read_bytes())
    assert re_manifest["dialect"] == "mqxliff"
    assert re_units[0].target == "New"
    assert re_units[0].state["mq_status"] == "PartiallyEdited"
    assert re_units[0].state["mq_proofread"] is False
    assert re_units[0].reviewed is False


def test_spoof_mqxliff_extension_or_note_text_stays_readonly_even_with_roundtrip_true(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    for label, payload in (
        ("ext-only", b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="a.txt"><body><trans-unit id="1"><source>Hi</source><target>Yo</target></trans-unit></body></file></xliff>'),
        ("note-spoof", f'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="a.txt"><body><trans-unit id="1"><source>Hi</source><target>Yo</target><note>{MQ_NS}</note></trans-unit></body></file></xliff>'.encode("utf-8")),
    ):
        imp = core.import_xliff_task(f"{label}.mqxliff", payload, roundtrip=True)
        assert imp["dialect"] == "mqxliff"
        assert imp["roundtrip"] is False
        out = tmp_path / f"{label}-out.mqxliff"
        with pytest.raises(ValueError, match="仅支持原字节"):
            core.export_xliff_task(imp["job_id"], out, write_targets=True)
        core.export_xliff_task(imp["job_id"], out, write_targets=False)
        assert out.read_bytes() == payload
