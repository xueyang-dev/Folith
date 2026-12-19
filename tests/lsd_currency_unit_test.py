"""#1092: pre-decimal £ s d currency is not a seconds unit."""
from __future__ import annotations

from folith.engine.glossary_checks import check_number_structure, check_unit_structure


def test_lsd_currency_is_not_reported_as_an_incomplete_second_unit():
    src = "Total cost of the survey was £1,284 7s 6d and the work took 5 km."
    tgt = "调查的总费用为1,284英镑7先令6便士，工作耗时5公里。"
    assert check_unit_structure(src, tgt, "简体中文") == []
    assert check_number_structure(src, tgt, "简体中文") == []


def test_lsd_shillings_and_pence_numbers_are_still_checked():
    src = "The total was £1 7s 6d."
    assert [item["detected_text"]
            for item in check_number_structure(src, "总计1英镑7先令。", "简体中文")] == ["6"]
    assert [item["detected_text"]
            for item in check_number_structure(src, "总计1英镑8先令6便士。", "简体中文")] == ["7"]


def test_seconds_outside_lsd_currency_still_report_unit_drift():
    src = "The total was £1 7s 6d and the wait was 7s."
    tgt = "总计1英镑7先令6便士，等待了8秒。"
    findings = check_unit_structure(src, tgt, "简体中文")
    assert [item["detected_text"] for item in findings] == ["7 s"]
    assert findings[0]["expected_unit"] == "s"
