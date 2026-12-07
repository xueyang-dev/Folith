"""Slice B Gate B tests for #145: SDLXLIFF bidirectional conf, comments, and round-trip edit write-back."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from lxml import etree as LET
import pytest

import core
from folith.interop.sdlxliff import SDL_NS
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


def _sdl_doc(seg_xml: str, seg_def_xml: str, doc_info_xml: str = "") -> bytes:
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:sdl="{SDL_NS}" sdl:version="1.0">
  {doc_info_xml}
  <file original="sample.docx" source-language="en-US" target-language="de-DE" datatype="x-sdlfilterframework2">
    <body>
      <trans-unit id="tu1">
        {seg_xml}
        <sdl:seg-defs>{seg_def_xml}</sdl:seg-defs>
      </trans-unit>
    </body>
  </file>
</xliff>'''.encode("utf-8")


@pytest.mark.parametrize("filename", SAMPLE_FILES)
def test_apache2_sdlxliff_fixtures_edited_roundtrip_gate_b(filename):
    """Gate B: editing unlocked segments on every Apache-2.0 fixture produces whitelist-only diffs and clean re-import."""
    source_bytes = (FIXTURES / filename).read_bytes()
    units, manifest = extract_xliff_units(source_bytes)
    assert manifest["dialect"] == "sdlxliff"

    edited = deepcopy(units)
    candidate = next(
        u for u in edited
        if u.source_plain.strip() and not u.locked and not u.target_anchors
    )
    new_target = candidate.target + " [GateB]"
    candidate.target = new_target

    output_bytes, report = write_roundtrip_xliff(source_bytes, edited)
    check = verify_roundtrip_xliff(source_bytes, output_bytes, report=report)
    assert check["ok"] is True, f"{filename} unexpected diffs: {check['unexpected']}"
    assert report["modified_units"] == 1
    assert check["whitelisted"]

    reimported, re_manifest = extract_xliff_units(output_bytes)
    assert re_manifest["dialect"] == "sdlxliff"
    assert [u.instance_id for u in reimported] == [u.instance_id for u in units]
    re_target = next(u for u in reimported if u.instance_id == candidate.instance_id)
    assert re_target.target == new_target
    orig_conf = candidate.state.get("sdl_conf", "")
    if orig_conf == "ApprovedTranslation":
        assert re_target.state.get("sdl_conf") == "Translated"
        assert re_target.reviewed is False
    elif not orig_conf:
        assert re_target.state.get("sdl_conf", "") == ""
        assert re_target.reviewed is False
    else:
        assert re_target.state.get("sdl_conf") == "Translated"
        assert re_target.reviewed is False


def test_conf_bidirectional_mapping_downgrade_and_signoff_preservation():
    """Verify Draft/Translated/ApprovedTranslation/ApprovedSignOff rules across edit & review."""
    xml = _sdl_doc(
        '''<source>A B C D</source>
        <seg-source>
          <mrk mtype="seg" mid="1">One</mrk>
          <mrk mtype="seg" mid="2">Two</mrk>
          <mrk mtype="seg" mid="3">Three</mrk>
          <mrk mtype="seg" mid="4">Four</mrk>
        </seg-source>
        <target>
          <mrk mtype="seg" mid="1">Eins</mrk>
          <mrk mtype="seg" mid="2">Zwei</mrk>
          <mrk mtype="seg" mid="3">Drei</mrk>
          <mrk mtype="seg" mid="4">Vier</mrk>
        </target>''',
        '''<sdl:seg id="1" conf="Draft"/>
        <sdl:seg id="2" conf="Translated"/>
        <sdl:seg id="3" conf="ApprovedTranslation"/>
        <sdl:seg id="4" conf="ApprovedSignOff"/>''',
    )
    units, manifest = extract_xliff_units(xml)
    by_mid = {u.source_anchor["seg"]: u for u in units}
    assert by_mid["1"].reviewed is False
    assert by_mid["2"].reviewed is False
    assert by_mid["3"].reviewed is True
    assert by_mid["4"].reviewed is True

    # Edit mid=1 (Draft -> Translated), promote mid=2 (Translated -> ApprovedTranslation),
    # edit mid=3 without re-review (ApprovedTranslation -> Translated), leave mid=4 untouched (SignOff preserved).
    state = {
        "pairs": [
            {
                "xliff_instance_id": by_mid["1"].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": by_mid["1"].source,
                "target": "Eins neu",
                "reviewed": False,
            },
            {
                "xliff_instance_id": by_mid["2"].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": by_mid["2"].source,
                "target": by_mid["2"].target,
                "reviewed": True,
            },
            {
                "xliff_instance_id": by_mid["3"].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": by_mid["3"].source,
                "target": "Drei neu",
                "reviewed": True,  # stale reviewed flag from import must NOT keep ApprovedTranslation on edited target
            },
            {
                "xliff_instance_id": by_mid["4"].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": by_mid["4"].source,
                "target": by_mid["4"].target,
                "reviewed": True,
            },
        ]
    }
    output, report = write_roundtrip_xliff(xml, state)
    assert verify_roundtrip_xliff(xml, output, report=report)["ok"] is True

    root = LET.fromstring(output)
    confs = {
        el.get("id"): el.get("conf")
        for el in root.findall(f".//{{{SDL_NS}}}seg")
    }
    assert confs == {
        "1": "Translated",
        "2": "ApprovedTranslation",
        "3": "Translated",
        "4": "ApprovedSignOff",
    }

    # SignOff unit with promote_reviewed=True must NEVER downgrade to ApprovedTranslation.
    promoted_signoff = deepcopy(units)
    promoted_signoff[3].state["promote_reviewed"] = True
    out_signoff, _ = write_roundtrip_xliff(xml, promoted_signoff)
    confs_signoff = {
        el.get("id"): el.get("conf")
        for el in LET.fromstring(out_signoff).findall(f".//{{{SDL_NS}}}seg")
    }
    assert confs_signoff["4"] == "ApprovedSignOff"

    # Clearing an ApprovedTranslation or ApprovedSignOff target downgrades conf to Draft.
    cleared = deepcopy(units)
    cleared[2].target = ""
    cleared[3].target = "   "
    out_cleared, report_cleared = write_roundtrip_xliff(xml, cleared)
    assert verify_roundtrip_xliff(xml, out_cleared, report=report_cleared)["ok"] is True
    confs_cleared = {
        el.get("id"): el.get("conf")
        for el in LET.fromstring(out_cleared).findall(f".//{{{SDL_NS}}}seg")
    }
    assert confs_cleared["3"] == "Draft"
    assert confs_cleared["4"] == "Draft"


@pytest.mark.parametrize("bad_conf", ["RejectedTranslation", "RejectedSignOff", "RejectedInternal", "CustomConf"])
def test_rejected_and_unknown_conf_are_explicitly_refused(bad_conf):
    xml = _sdl_doc(
        '<source>Hi</source><seg-source><mrk mtype="seg" mid="1">Hi</mrk></seg-source><target><mrk mtype="seg" mid="1">Hallo</mrk></target>',
        f'<sdl:seg id="1" conf="{bad_conf}"/>',
    )
    with pytest.raises(XliffStructureError, match=bad_conf):
        extract_xliff_units(xml)


def test_x_sdl_comment_preserved_untouched_and_refused_on_edit_or_orphan_cid():
    source_bytes = (FIXTURES / "QuotesSample.docx.sdlxliff").read_bytes()
    units, _ = extract_xliff_units(source_bytes)
    commented = next(u for u in units if u.source_anchor.get("seg") == "1")
    assert commented.target_anchors and commented.target_anchors[0]["mtype"] == "x-sdl-comment"

    # Editing another segment preserves doc-info/cmt-defs and untouched x-sdl-comment verbatim.
    mod = deepcopy(units)
    edited_seg3 = next(u for u in mod if u.source_anchor.get("seg") == "3")
    edited_seg3.target = edited_seg3.target + " [UntouchedComment]"
    out, report = write_roundtrip_xliff(source_bytes, mod)
    assert verify_roundtrip_xliff(source_bytes, out, report=report)["ok"] is True
    out_root = LET.fromstring(out)
    cids = {el.get("id") for el in out_root.findall(f"{{{SDL_NS}}}doc-info/{{{SDL_NS}}}cmt-defs/{{{SDL_NS}}}cmt-def")}
    assert "c99c2378-dbdc-4d19-8956-9d3781bf2444" in cids
    assert out_root.find(".//{urn:oasis:names:tc:xliff:document:1.2}mrk[@mtype='x-sdl-comment']") is not None

    # Editing or clearing the commented segment itself must be refused cleanly.
    bad_edit = deepcopy(units)
    next(u for u in bad_edit if u.source_anchor.get("seg") == "1").target = "Changed"
    with pytest.raises(XliffStructureError):
        write_roundtrip_xliff(source_bytes, bad_edit)

    bad_clear = deepcopy(units)
    next(u for u in bad_clear if u.source_anchor.get("seg") == "1").target = ""
    with pytest.raises(XliffStructureError):
        write_roundtrip_xliff(source_bytes, bad_clear)

    # Orphan sdl:cid not declared under doc-info/cmt-defs must be rejected on extract.
    orphan = _sdl_doc(
        '<source>Hi</source><seg-source><mrk mtype="seg" mid="1">Hi</mrk></seg-source>'
        '<target><mrk mtype="seg" mid="1"><mrk mtype="x-sdl-comment" sdl:cid="missing-cid">Hallo</mrk></mrk></target>',
        '<sdl:seg id="1" conf="Translated"/>',
    )
    with pytest.raises(XliffStructureError, match="missing-cid"):
        extract_xliff_units(orphan)


def test_locked_sdl_seg_cannot_be_overwritten_on_roundtrip(tmp_path, monkeypatch):
    source_bytes = (FIXTURES / "QuotesSample.docx.sdlxliff").read_bytes()
    units, _ = extract_xliff_units(source_bytes)
    locked_unit = next(u for u in units if u.source_anchor.get("seg") == "5")
    assert locked_unit.locked is True
    mod = deepcopy(units)
    next(u for u in mod if u.source_anchor.get("seg") == "5").target = "Tampered"
    out, report = write_roundtrip_xliff(source_bytes, mod)
    assert verify_roundtrip_xliff(source_bytes, out, report=report)["ok"] is True
    assert report["modified_units"] == 0
    assert report["locked_units"] >= 2
    assert out == source_bytes or verify_roundtrip_xliff(source_bytes, out)["diff_count"] == 0

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    imported = core.import_xliff_task("QuotesSample.docx.sdlxliff", source_bytes)
    state = core.load_job_state(imported["job_id"])
    next(p for p in state["pairs"] if p["external_segment"]["seg"] == "5")["target"] = "Tampered"
    core.save_job_state(imported["job_id"], state)
    with pytest.raises(ValueError, match="锁定段"):
        core.export_xliff_task(imported["job_id"], tmp_path / "out.sdlxliff", write_targets=True)


def test_core_sdlxliff_roundtrip_and_readonly_safety_gates(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    source_bytes = (FIXTURES / "QuotesSample.docx.sdlxliff").read_bytes()
    imported = core.import_xliff_task("QuotesSample.docx.sdlxliff", source_bytes)
    assert imported["dialect"] == "sdlxliff"
    assert imported["roundtrip"] is True

    state = core.load_job_state(imported["job_id"])
    by_seg = {p["external_segment"]["seg"]: p for p in state["pairs"]}
    assert by_seg["1"]["readonly_reason"] == "comment_or_pi_in_target"
    assert by_seg["5"]["readonly_reason"] == "locked"
    assert by_seg["3"]["readonly"] is False
    assert by_seg["6"]["readonly"] is False

    # Edit mid=4 (Draft -> Translated) and mid=6 (ApprovedTranslation -> Translated).
    target4 = by_seg["4"]["target"] + " [DraftEdited]"
    target6 = by_seg["6"]["target"] + " [Revoked]"
    by_seg["4"]["target"] = target4
    by_seg["6"]["target"] = target6
    core.save_job_state(imported["job_id"], state)

    out = tmp_path / "quotes-out.sdlxliff"
    res = core.export_xliff_task(imported["job_id"], out, write_targets=True)
    assert res["verification"]["ok"] is True
    reimported = core.import_xliff_task("quotes-out.sdlxliff", out.read_bytes())
    re_state = core.load_job_state(reimported["job_id"])
    re_by_seg = {p["external_segment"]["seg"]: p for p in re_state["pairs"]}
    assert re_by_seg["4"]["target"] == target4
    assert re_by_seg["6"]["target"] == target6
    assert re_by_seg["6"]["reviewed"] is False
    assert re_by_seg["5"]["reviewed"] is True

    # Explicit roundtrip=False keeps mqxliff strictly read-only on write_targets=True.
    mq_path = FIXTURES.parent / "mqxliff"
    mq_files = sorted(mq_path.glob("*.mqxliff")) if mq_path.is_dir() else []
    if mq_files:
        mq_job = core.import_xliff_task(
            mq_files[0].name, mq_files[0].read_bytes(), roundtrip=False,
        )
        assert mq_job["roundtrip"] is False
        with pytest.raises(ValueError, match="仅支持原字节"):
            core.export_xliff_task(mq_job["job_id"], tmp_path / "mq-out.mqxliff", write_targets=True)


@pytest.mark.parametrize(
    "label,extra_note,force_roundtrip",
    [
        ("suffix-only", "", None),
        ("URI-in-note", f"<note>{SDL_NS}</note>", None),
        ("explicit-roundtrip", "", True),
    ],
)
def test_fake_sdlxliff_without_declared_xmlns_stays_readonly(
    tmp_path, monkeypatch, label, extra_note, force_roundtrip,
):
    """CX-126: extension, note text containing SDL URI, and roundtrip=True cannot unlock non-SDL XML."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    src = (
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a.txt" source-language="en" target-language="de"><body>'
        f'<trans-unit id="u"><source>Hello {label}</source><target>Alt</target>{extra_note}</trans-unit>'
        '</body></file></xliff>'
    ).encode("utf-8")

    imported = core.import_xliff_task(f"{label}.sdlxliff", src, roundtrip=force_roundtrip)
    assert imported["dialect"] == "sdlxliff"
    assert imported["roundtrip"] is False
    state = core.load_job_state(imported["job_id"])
    assert all(pair.get("readonly") for pair in state["pairs"])

    out = tmp_path / f"{label}-out.sdlxliff"
    out.write_bytes(b"keep-intact")
    with pytest.raises(ValueError, match="仅支持原字节"):
        core.export_xliff_task(imported["job_id"], out, write_targets=True)
    assert out.read_bytes() == b"keep-intact"

    core.export_xliff_task(imported["job_id"], out, write_targets=False)
    assert out.read_bytes() == src


def test_file_level_sdl_xmlns_is_supported_for_roundtrip(tmp_path, monkeypatch):
    """SDL_NS declared via xmlns:sdl on <file> parses cleanly as genuine SDLXLIFF."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    src = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        f'<file original="a.docx" xmlns:sdl="{SDL_NS}" sdl:version="1.0" source-language="en" target-language="de"><body>'
        '<trans-unit id="u"><source>Hi</source><seg-source><mrk mtype="seg" mid="1">Hi</mrk></seg-source>'
        '<target><mrk mtype="seg" mid="1">Hallo</mrk></target>'
        '<sdl:seg-defs><sdl:seg id="1" conf="Translated"/></sdl:seg-defs></trans-unit>'
        '</body></file></xliff>'
    ).encode("utf-8")
    imported = core.import_xliff_task("file-xmlns.sdlxliff", src)
    assert imported["dialect"] == "sdlxliff"
    assert imported["roundtrip"] is True
    core.save_translation_edit(imported["job_id"], 0, "Hallo neu")
    out = tmp_path / "out.sdlxliff"
    res = core.export_xliff_task(imported["job_id"], out, write_targets=True)
    assert res["verification"]["ok"] is True


def test_mixed_xliff_approval_status_in_sdlxliff_is_refused_before_export(tmp_path, monkeypatch):
    """CX-126: mixed approved/state attrs alongside sdl:seg/@conf are refused on both public and core paths."""
    raw = _sdl_doc(
        '<source>Hello</source><seg-source><mrk mtype="seg" mid="1">Hello</mrk></seg-source>'
        '<target state="final"><mrk mtype="seg" mid="1">Alt</mrk></target>',
        '<sdl:seg id="1" conf="ApprovedSignOff"/>',
    ).replace(b'<trans-unit id="tu1">', b'<trans-unit id="tu1" approved="yes">')
    units, manifest = extract_xliff_units(raw)
    mod = deepcopy(units)
    mod[0].target = "Neu"
    with pytest.raises(XliffStructureError, match="混合状态属性"):
        write_roundtrip_xliff(raw, mod)

    state_payload = {
        "pairs": [
            {
                "xliff_instance_id": units[0].instance_id,
                "xliff_source_hash": manifest["source_hash"],
                "source": units[0].source,
                "target": "Neu",
                "reviewed": True,
            }
        ]
    }
    with pytest.raises(XliffStructureError, match="混合状态属性"):
        write_roundtrip_xliff(raw, state_payload)

    # No-op export still preserves mixed file cleanly without inventing diffs.
    noop_out, report = write_roundtrip_xliff(raw, units)
    assert verify_roundtrip_xliff(raw, noop_out, report=report)["diff_count"] == 0

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    imported = core.import_xliff_task("mixed.sdlxliff", raw)
    state = core.load_job_state(imported["job_id"])
    state["pairs"][0]["target"] = "Neu"
    core.save_job_state(imported["job_id"], state)
    out = tmp_path / "mixed-out.sdlxliff"
    out.write_bytes(b"keep-mixed")
    with pytest.raises(ValueError, match="状态"):
        core.export_xliff_task(imported["job_id"], out, write_targets=True)
    assert out.read_bytes() == b"keep-mixed"
