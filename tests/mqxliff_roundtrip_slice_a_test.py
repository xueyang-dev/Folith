"""Slice A tests for #146: MQXLIFF dialect hooks, MIT/synthetic no-op gates, and read-only enforcement."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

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
def test_mit_mqxliff_fixtures_pass_slice_a_noop_roundtrip_gate(filename):
    source_bytes = (FIXTURES / filename).read_bytes()
    units, manifest = extract_xliff_units(source_bytes)
    assert manifest["dialect"] == "mqxliff"
    assert units

    output_bytes, report = write_roundtrip_xliff(source_bytes, units)
    check = verify_roundtrip_xliff(source_bytes, output_bytes, report=report)
    assert check["ok"] is True
    assert check["diff_count"] == 0
    assert check["unexpected"] == []


def test_translation_status_and_locked_fixtures_map_mq_attrs_accurately():
    units, manifest = extract_xliff_units((FIXTURES / "translation_status.mqxliff").read_bytes())
    assert manifest["dialect"] == "mqxliff"
    statuses = {u.state.get("mq_status", "") for u in units}
    assert statuses == {
        "NotStarted",
        "PartiallyEdited",
        "PreTranslated",
        "ManuallyConfirmed",
        "Reviewer1Confirmed",
        "Proofread",
    }
    assert [u.reviewed for u in units if u.state.get("mq_status") in ("NotStarted", "PartiallyEdited", "PreTranslated")] == [False] * 6
    assert [u.reviewed for u in units if u.state.get("mq_status") in ("ManuallyConfirmed", "Reviewer1Confirmed", "Proofread")] == [True] * 6
    assert all(u.state.get("mq_proofread") is True for u in units if u.state.get("mq_status") == "Proofread")

    mt_units, _ = extract_xliff_units((FIXTURES / "mt.mqxliff").read_bytes())
    assert all(not u.reviewed for u in mt_units)
    assert {"MachineTranslated", "PreTranslated"} == {u.state.get("mq_status") for u in mt_units}

    locked_units, _ = extract_xliff_units((FIXTURES / "locked.mqxliff").read_bytes())
    assert sum(1 for u in locked_units if u.locked and u.state.get("mq_locked")) == 1


def test_synthetic_mqxliff_variants_and_lock_presence_as_value():
    # File-level xmlns:mq declaration + presence-as-value mq:locked="locked" without translate="no".
    synthetic = _mq_doc(
        '<trans-unit id="1" mq:status="PreTranslated">'
        '<source>Hello</source><target>Konnichiwa</target>'
        '</trans-unit>'
        '<trans-unit id="2" mq:status="ManuallyConfirmed" mq:locked="locked">'
        '<source>Keep locked</source><target>Fixed</target>'
        '</trans-unit>',
        header_extra='<mq:docinformation xmlns="MQXliff"><mq:versioninfos/></mq:docinformation>',
        root_attrs="",
        file_attrs=f'xmlns:mq="{MQ_NS}"',
    )
    units, manifest = extract_xliff_units(synthetic)
    assert manifest["dialect"] == "mqxliff"
    assert units[0].reviewed is False and units[0].locked is False
    assert units[1].reviewed is True and units[1].locked is True and units[1].state["mq_locked"] is True

    out, report = write_roundtrip_xliff(synthetic, units)
    assert verify_roundtrip_xliff(synthetic, out, report=report)["diff_count"] == 0


def test_unknown_mq_nodes_and_unsampled_statuses_are_explicitly_refused():
    unknown_node = _mq_doc(
        '<trans-unit id="1"><source>Hi</source><mq:unknown-block/></trans-unit>'
    )
    with pytest.raises(XliffStructureError, match="unknown-block"):
        extract_xliff_units(unknown_node)

    unknown_warnings = _mq_doc(
        '<trans-unit id="1"><source>Hi</source><mq:warnings99/></trans-unit>'
    )
    with pytest.raises(XliffStructureError, match="warnings99"):
        extract_xliff_units(unknown_warnings)

    for bad_status in ("Reviewer2Confirmed", "Reviewer3Confirmed", "CustomState"):
        bad_doc = _mq_doc(
            f'<trans-unit id="1" mq:status="{bad_status}"><source>Hi</source><target>Yo</target></trans-unit>'
        )
        with pytest.raises(XliffStructureError, match=bad_status):
            extract_xliff_units(bad_doc)

    # Simultaneous SDL + MQ namespace declarations must be refused explicitly.
    dual = _mq_doc(
        '<trans-unit id="1"><source>Hi</source></trans-unit>',
        root_attrs=f'xmlns:mq="{MQ_NS}" xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0"',
    )
    with pytest.raises(XliffStructureError, match="同时声明"):
        extract_xliff_units(dual)


def test_slice_b_unlocks_core_mqxliff_roundtrip_and_keeps_spoof_readonly(tmp_path, monkeypatch):
    source_bytes = (FIXTURES / "mt.mqxliff").read_bytes()
    units, manifest = extract_xliff_units(source_bytes)

    edited = deepcopy(units)
    edited[0].target = edited[0].target + " [SliceB]"
    out1, report1 = write_roundtrip_xliff(source_bytes, edited)
    assert verify_roundtrip_xliff(source_bytes, out1, report=report1)["ok"] is True
    re1, _ = extract_xliff_units(out1)
    assert re1[0].target == edited[0].target
    assert re1[0].state.get("mq_status") == "PartiallyEdited"

    promoted = deepcopy(units)
    promoted[0].state["promote_reviewed"] = True
    out2, report2 = write_roundtrip_xliff(source_bytes, promoted)
    assert verify_roundtrip_xliff(source_bytes, out2, report=report2)["ok"] is True
    re2, _ = extract_xliff_units(out2)
    assert re2[0].state.get("mq_status") == "ManuallyConfirmed"
    assert re2[0].reviewed is True

    state = {
        "pairs": [
            {
                "xliff_instance_id": u.instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": u.source,
                "target": (u.target + " [SliceB]") if idx == 0 else u.target,
                "reviewed": u.reviewed,
            }
            for idx, u in enumerate(units)
            if u.source_plain.strip()
        ]
    }
    out3, report3 = build_roundtrip_xliff(state, source_bytes)
    assert verify_roundtrip_xliff(source_bytes, out3, report=report3)["ok"] is True

    # Core task import/export unlocks real MQXLIFF round-trip while spoof .mqxliff stays read-only.
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    imported = core.import_xliff_task("mt.mqxliff", source_bytes)
    assert imported["dialect"] == "mqxliff"
    assert imported["roundtrip"] is True
    out = tmp_path / "out.mqxliff"
    res = core.export_xliff_task(imported["job_id"], out, write_targets=True)
    assert res["verification"]["ok"] is True

    spoof = (
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a.txt" source-language="en" target-language="ja"><body>'
        f'<trans-unit id="u1"><source>Hello</source><target>Alt</target><note>{MQ_NS}</note></trans-unit>'
        '</body></file></xliff>'
    ).encode("utf-8")
    assert extract_xliff_units(spoof)[1]["dialect"] == "xliff12"
    spoof_job = core.import_xliff_task("spoof.mqxliff", spoof, roundtrip=True)
    assert spoof_job["dialect"] == "mqxliff"
    assert spoof_job["roundtrip"] is False
    with pytest.raises(ValueError, match="仅支持原字节"):
        core.export_xliff_task(spoof_job["job_id"], tmp_path / "spoof-out.mqxliff", write_targets=True)
    core.export_xliff_task(spoof_job["job_id"], tmp_path / "spoof-raw.mqxliff", write_targets=False)
    assert (tmp_path / "spoof-raw.mqxliff").read_bytes() == spoof
