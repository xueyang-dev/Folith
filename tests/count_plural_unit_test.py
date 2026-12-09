"""#859: counted plurals ("three 7s") are digits, not seconds."""
from __future__ import annotations

import pytest

from folith.engine.glossary_checks import check_number_structure, check_unit_structure


def test_counted_plural_is_not_a_second_quantity():
    src = "The page displayed three 7s in a row."
    tgt = "这一页连着显示了三个7。"
    assert check_unit_structure(src, tgt, "简体中文") == []
    assert check_number_structure(src, tgt, "简体中文") == []


def test_counted_plural_number_still_uses_number_integrity():
    findings = check_number_structure(
        "The page displayed three 7s in a row.",
        "这一页连着显示了三个。",
        "简体中文",
    )
    assert [item["detected_text"] for item in findings] == ["7"]
    assert findings[0]["kind"] == "number"


@pytest.mark.parametrize("src", [
    "Wait 7s before continuing.",
    "Wait 7 s before continuing.",
])
def test_tight_and_spaced_seconds_keep_the_unit_rule(src):
    assert check_unit_structure(src, "继续之前等待7秒。", "简体中文") == []
    assert check_number_structure(src, "继续之前等待7秒。", "简体中文") == []
    findings = check_unit_structure(src, "继续之前等待8秒。", "简体中文")
    assert [item["detected_text"] for item in findings] == ["7 s"]
    assert findings[0]["expected_unit"] == "s"


def test_spaced_count_stays_a_quantity():
    """Only the solid ``s`` is a plural; ``7 s`` remains a measured duration."""
    findings = check_unit_structure(
        "The page displayed three 7 s in a row.",
        "这一页连着显示了三个7。",
        "简体中文",
    )
    assert [item["detected_text"] for item in findings] == ["7 s"]
