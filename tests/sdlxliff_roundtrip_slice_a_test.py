"""Slice A tests for #145: SDLXLIFF dialect hooks and 4 Apache-2.0 no-op gates."""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith.interop.xliff_roundtrip import (
    XliffStructureError,
    extract_xliff_units,
    verify_roundtrip_xliff,
    write_roundtrip_xliff,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sdlxliff"

SAMPLE_FILES = (
    "QuotesSample.docx.sdlxliff",
    "SamplePhotoPrinter.doc.sdlxliff",
    "TTSExample.docx.sdlxliff",
    "quickplace.docx.sdlxliff",
)


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_apache2_sdlxliff_fixtures_pass_noop_roundtrip_gate(filename):
    source_bytes = (FIXTURES / filename).read_bytes()
    units, manifest = extract_xliff_units(source_bytes)
    assert manifest["dialect"] == "sdlxliff"
    assert units

    output_bytes, report = write_roundtrip_xliff(source_bytes, units)
    check = verify_roundtrip_xliff(source_bytes, output_bytes, report=report)
    assert check["ok"] is True
    assert check["diff_count"] == 0
    assert check["unexpected"] == []


def test_quotes_sample_reads_nested_mrk_and_sdl_seg_lock_and_conf():
    source_bytes = (FIXTURES / "QuotesSample.docx.sdlxliff").read_bytes()
    units, manifest = extract_xliff_units(source_bytes)
    assert manifest["dialect"] == "sdlxliff"

    # QuotesSample embeds <mrk mtype="seg"> inside <g> wrappers and mixes conf values.
    by_mid = {u.source_anchor["seg"]: u for u in units if u.source_anchor.get("seg")}
    assert len(by_mid) == 8
    assert by_mid["1"].target_anchors[0]["mtype"] == "x-sdl-comment"
    locked_mids = {mid for mid, u in by_mid.items() if u.state.get("sdl_locked")}
    assert locked_mids == {"5", "8"}
    assert by_mid["5"].locked is True
    assert by_mid["7"].state.get("sdl_conf", "") == ""

    confs = {u.state.get("sdl_conf", "") for u in units}
    assert {"Draft", "Translated", "ApprovedTranslation", "ApprovedSignOff"} <= confs
    reviewed_units = [u for u in units if u.state.get("sdl_conf") in ("ApprovedTranslation", "ApprovedSignOff")]
    assert reviewed_units and all(u.reviewed is True for u in reviewed_units)


def test_sample_photo_printer_handles_placeholder_only_seg_source_and_translate_no():
    source_bytes = (FIXTURES / "SamplePhotoPrinter.doc.sdlxliff").read_bytes()
    units, _manifest = extract_xliff_units(source_bytes)

    locked_units = [u for u in units if u.locked]
    assert len(locked_units) >= 26
    placeholder_only = [u for u in units if not u.source_plain.strip()]
    assert len(placeholder_only) >= 4


def test_sdl_version_mismatch_and_unknown_sdl_nodes_are_refused():
    bad_version = b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0" sdl:version="2.0">
  <file original="a.docx"><body><trans-unit id="1"><source>Hi</source></trans-unit></body></file>
</xliff>'''
    with pytest.raises(XliffStructureError, match="2.0"):
        extract_xliff_units(bad_version)

    unknown_ext = b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0" sdl:version="1.0">
  <file original="a.docx"><body><trans-unit id="1"><source>Hi</source><sdl:unknown-block/></trans-unit></body></file>
</xliff>'''
    with pytest.raises(XliffStructureError, match="unknown-block"):
        extract_xliff_units(unknown_ext)


def test_slice_a_keeps_core_sdlxliff_writeback_readonly_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    source_bytes = (FIXTURES / "TTSExample.docx.sdlxliff").read_bytes()
    imported = core.import_xliff_task("TTSExample.docx.sdlxliff", source_bytes)
    assert imported["dialect"] == "sdlxliff"
    out = tmp_path / "out.sdlxliff"
    with pytest.raises(ValueError, match="仅支持原字节"):
        core.export_xliff_task(imported["job_id"], out, write_targets=True)


def test_public_roundtrip_api_refuses_editing_sdlxliff_in_slice_a():
    """CX-124: public write_roundtrip_xliff/build_roundtrip_xliff must refuse edited SDLXLIFF."""
    from folith.interop.xliff_roundtrip import build_roundtrip_xliff

    source_bytes = (FIXTURES / "QuotesSample.docx.sdlxliff").read_bytes()
    units, manifest = extract_xliff_units(source_bytes)
    target_unit = next(u for u in units if u.source_anchor.get("seg") == "6")
    assert not target_unit.locked
    assert target_unit.state.get("sdl_conf") == "ApprovedTranslation"

    edited = [type(u).from_dict(u.to_dict()) for u in units]
    edited_unit = next(u for u in edited if u.source_anchor.get("seg") == "6")
    edited_unit.target = edited_unit.target + " [CX-124]"
    with pytest.raises(XliffStructureError, match="Slice A"):
        write_roundtrip_xliff(source_bytes, edited)

    state = {
        "pairs": [
            {
                "xliff_instance_id": u.instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": u.source,
                "target": (u.target + " [CX-124]") if u is target_unit else u.target,
                "reviewed": u.reviewed,
            }
            for u in units
            if u.source_plain.strip()
        ]
    }
    with pytest.raises(XliffStructureError, match="Slice A"):
        build_roundtrip_xliff(state, source_bytes)
