"""#527/#596: XLIFF 1.2 output follows the standard and honest state mapping.

Includes the CX-16 blockers: approval lives on ``trans-unit``, datatype and
language values are ones ``xs:language`` / ``AttrType_datatype`` accept, unit
ids are unique and XML-parseable, real-storage locked/inline segments are
refused with a 1-based segment number, and real exclusion records are exported
(``translate="no"`` + reason note) instead of being dropped.
"""
from __future__ import annotations

import sys
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from folith.interop import xliff_writer  # noqa: E402
from xliff12_schema_validation_test import SCHEMAS, _issues  # noqa: E402

NS = {"x": "urn:oasis:names:tc:xliff:document:1.2"}


def _job(**over):
    job = {
        "filename": "sample.docx",
        "source_lang": "en", "target_lang": "zh-CN", "source_type": "docx",
        "pairs": [
            {"uid": "s-1", "source": "Hello", "target": ""},
            {"uid": "s-2", "source": "World & <friends>", "target": "世界"},
            {"uid": "s-3", "source": "Confirmed", "target": "已确认",
             "review_status": "approved"},
            {"uid": "s-4", "source": "Skipped", "target": "跳过", "excluded": True},
        ],
    }
    job.update(over)
    return job


def _units(xml):
    return ET.fromstring(xml).findall(".//x:trans-unit", NS)


def _assert_valid(xml: str):
    data = xml.encode("utf-8")
    for name, schema in SCHEMAS:
        issues = _issues(schema, data)
        assert not issues, f"{name} 校验失败：{issues}"


def test_document_is_valid_xliff_12_with_unique_stable_ids():
    xml = xliff_writer.build_xliff(_job())
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    units = _units(xml)
    assert [u.attrib["id"] for u in units] == ["seg-s-1", "seg-s-2", "seg-s-3", "seg-s-4"]
    assert len({u.attrib["id"] for u in units}) == 4
    assert xliff_writer.build_xliff(_job()) == xml, "re-export is stable"
    _assert_valid(xml)


def test_state_and_approval_live_on_the_trans_unit():
    units = _units(xliff_writer.build_xliff(_job(), open_findings=[1]))
    states = [u.find("x:target", NS).get("state") for u in units]
    assert states == ["new", "needs-review-translation", "signed-off", "new"]
    # CX-16 blocker 1: XLIFF 1.2 allows approved only on <trans-unit>; the
    # strict schema rejects it on <target>.
    assert units[2].attrib.get("approved") == "yes"
    assert units[2].find("x:target", NS).get("approved") is None
    assert units[3].attrib.get("translate") == "no"
    assert units[3].find("x:note", NS) is not None
    assert units[0].find("x:target", NS).get("approved") is None


def test_approved_translation_is_schema_valid_and_round_trips_as_reviewed(
        tmp_path, monkeypatch):
    import core
    from folith.qt import xliff_io

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    xml = xliff_writer.build_xliff(_job(pairs=[
        {"uid": "approved", "source": "Signed", "target": "已签核",
         "review_status": "approved"}]))
    _assert_valid(xml)
    path = tmp_path / "approved.xlf"
    path.write_text(xml, encoding="utf-8")
    imported = xliff_io.import_file(str(path))
    state = core.load_job_state(imported["job_id"])
    assert state["pairs"][0]["target"] == "已签核"
    assert state["pairs"][0]["reviewed"] is True


def test_human_edit_without_approval_is_only_translated():
    units = _units(xliff_writer.build_xliff(_job(pairs=[
        {"uid": "x", "source": "A", "target": "甲", "human_edited": True}])))
    assert units[0].find("x:target", NS).get("state") == "translated"
    assert units[0].attrib.get("approved") is None


def test_datatype_values_are_the_ones_the_schema_accepts():
    # CX-16 blocker 3: datatype="docx" is rejected by both official XSDs.
    for name, expected in (("docx", "x-docx"), ("epub", "x-epub"),
                           ("pdf", "x-pdf"), ("txt", "plaintext"),
                           ("md", "plaintext")):
        job = _job(filename=f"book.{name}", source_type=name)
        file_el = ET.fromstring(xliff_writer.build_xliff(job)).find("x:file", NS)
        assert file_el.attrib["datatype"] == expected
        _assert_valid(xliff_writer.build_xliff(job))


def test_plain_text_datatype_stays_the_schema_value():
    job = _job(filename="book.txt", source_type="plaintext")
    file_el = ET.fromstring(xliff_writer.build_xliff(job)).find("x:file", NS)
    assert file_el.attrib["datatype"] == "plaintext"
    _assert_valid(xliff_writer.build_xliff(job))


def test_localized_language_names_become_language_tags():
    # CX-16 blocker 3: target-language="日本語" is not xs:language.
    for value, expected in (("日本語", "ja"), ("简体中文", "zh-CN"),
                            ("English", "en"), ("Français", "fr"),
                            ("klingon-ish", "und")):
        xml = xliff_writer.build_xliff(_job(target_lang=value))
        file_el = ET.fromstring(xml).find("x:file", NS)
        assert file_el.attrib["target-language"] == expected
        _assert_valid(xml)


def test_duplicate_ids_get_unique_suffixes():
    # CX-16 blocker 4: ids dup-2/dup/dup produced two seg-dup-2 units.
    job = _job(pairs=[
        {"uid": "dup-2", "source": "First", "target": "一"},
        {"uid": "dup", "source": "Second", "target": "二"},
        {"uid": "dup", "source": "Third", "target": "三"},
    ])
    units = _units(xliff_writer.build_xliff(job))
    ids = [unit.attrib["id"] for unit in units]
    assert len(set(ids)) == 3
    _assert_valid(xliff_writer.build_xliff(job))


def test_xml_unsafe_ids_are_sanitised_not_emitted_raw():
    # CX-16 blocker 3: an id containing U+0001 produced unparseable XML.
    job = _job(pairs=[{"uid": "broken\x01id", "source": "A", "target": "甲"}])
    xml = xliff_writer.build_xliff(job)
    unit = _units(xml)[0]
    assert "\x01" not in unit.attrib["id"]
    _assert_valid(xml)


def test_locked_segment_is_refused_with_a_one_based_segment_number():
    # CX-16 blocker 2: real imports store the lock in external_segment.locked,
    # not in a top-level flag; the old writer silently exported the segment.
    pair = {"uid": "locked", "source": "Protected", "target": "受保护",
            "external_segment": {"locked": True,
                                 "locked_attribute": "c:locked=true"}}
    with pytest.raises(ValueError) as error:
        xliff_writer.build_xliff(_job(pairs=[
            {"uid": "ok", "source": "A", "target": "甲"}, pair]))
    message = str(error.value)
    assert "段 2" in message, "segments are numbered from one for the user"
    assert "锁定" in message and "c:locked=true" in message
    assert "内联标签" not in message, "the lock reason must not be the generic one"


def test_locked_and_inline_segments_are_reported_together_with_reasons():
    # CX-16 blocker 2: the old message was one generic "lock or inline tag" and
    # said "segment 0"; a task with both must name both, one-based.
    job = _job(pairs=[
        {"uid": "locked", "source": "Protected", "target": "受保护",
         "external_segment": {"locked": True, "locked_attribute": "c:locked=true"}},
        {"uid": "inline", "source": "Click t1.", "target": "اضغط t1."},
    ])
    with pytest.raises(ValueError) as error:
        xliff_writer.build_xliff(job)
    message = str(error.value)
    assert "段 1" in message and "锁定" in message
    assert "段 2" in message and "内联标签" in message and "t1" in message


def test_inline_tag_segment_is_refused_with_its_tag_ids():
    pair = {"uid": "inline", "source": "Click \ue000t1\ue001 and keep.",
            "target": "اضغط \ue000t1\ue001 وأبقِ.",
            "external_segment": {"locked": False}}
    with pytest.raises(ValueError) as error:
        xliff_writer.build_xliff(_job(pairs=[pair]))
    message = str(error.value)
    assert "段 1" in message
    assert "内联标签" in message and "t1" in message
    assert "锁定" not in message


def test_real_exclusion_records_are_exported_not_dropped():
    # CX-16 blocker 4: the real exclusion entry point moves a segment out of
    # pairs into excluded_segments; the old writer dropped it entirely.
    job = _job(
        filename="synthetic-exclusion.txt", source_type="txt",
        pairs=[{"uid": "retained", "source": "Keep me", "target": "ابقني"}],
        excluded_segments=[{
            "excluded_id": "x000001", "index": 0,
            "source": "Source to exclude", "target": "ترجمة",
            "before_source": "", "after_source": "Keep me",
            "reason": "synthetic reason"}])
    xml = xliff_writer.build_xliff(job)
    units = _units(xml)
    assert [unit.attrib["id"] for unit in units] == [
        "seg-x000001", "seg-retained"]
    excluded = units[0]
    assert excluded.attrib["translate"] == "no"
    assert excluded.find("x:target", NS).get("state") == "new"
    assert "synthetic reason" in (excluded.find("x:note", NS).text or "")
    assert units[1].attrib.get("translate") is None
    _assert_valid(xml)


def test_excluded_segment_anchors_keep_the_original_order():
    job = _job(
        filename="anchors.txt", source_type="txt",
        pairs=[{"uid": "one", "source": "One", "target": "一"},
               {"uid": "two", "source": "Two", "target": "二"}],
        excluded_segments=[{
            "excluded_id": "x000002", "index": 1,
            "source": "Between", "target": "",
            "before_source": "One", "after_source": "Two", "reason": ""}])
    ids = [unit.attrib["id"] for unit in _units(xliff_writer.build_xliff(job))]
    assert ids == ["seg-one", "seg-x000002", "seg-two"]


def test_multiple_excluded_segments_keep_the_source_order():
    """CX-79 blocker 2: two real exclusions used to swap when inserted."""
    job = _job(
        filename="order.txt", source_type="txt",
        pairs=[{"uid": "p0", "source": "S0", "target": "零"},
               {"uid": "p2", "source": "S2", "target": "二"},
               {"uid": "p4", "source": "S4", "target": "四"}],
        excluded_segments=[
            {"excluded_id": "x000000", "index": 1,
             "source": "S1", "target": "", "before_source": "S0",
             "after_source": "S2", "reason": "first"},
            {"excluded_id": "x000001", "index": 3,
             "source": "S3", "target": "", "before_source": "S2",
             "after_source": "S4", "reason": "second"},
        ])
    units = _units(xliff_writer.build_xliff(job))
    assert [unit.find("x:source", NS).text for unit in units] == [
        "S0", "S1", "S2", "S3", "S4"]
    assert [unit.attrib["id"] for unit in units] == [
        "seg-p0", "seg-x000000", "seg-p2", "seg-x000001", "seg-p4"]
    _assert_valid(xliff_writer.build_xliff(job))


def test_escaping_and_canonical_language_attributes():
    file_el = ET.fromstring(xliff_writer.build_xliff(_job())).find("x:file", NS)
    assert file_el.attrib["source-language"] == "en"
    assert file_el.attrib["target-language"] == "zh-CN"
    assert file_el.attrib["original"] == "sample.docx"
    assert _units(xliff_writer.build_xliff(_job()))[1].find("x:source", NS).text == \
        "World & <friends>"


def test_invalid_xml10_character_is_rejected():
    with pytest.raises(ValueError):
        xliff_writer.build_xliff(_job(pairs=[
            {"uid": "bad", "source": "a\x00b", "target": "x"}]))
