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


def test_counted_number_followed_by_duration_noun_stays_a_quantity():
    """`two 7s delays` counts delays; the 7s is still a real duration."""
    src = "The system recorded two 7s delays."
    tgt = "系统记录了两次7分钟延迟。"
    units = check_unit_structure(src, tgt, "简体中文")
    assert [item["detected_text"] for item in units] == ["7 s"]
    assert units[0]["expected_unit"] == "s"
    assert check_number_structure(src, tgt, "简体中文") == []


def test_target_counted_plural_satisfies_number_integrity():
    src = "The page displayed three 7s in a row."
    assert check_number_structure(
        src, "The display showed three 7s in sequence.", "简体中文") == []
    assert check_unit_structure(
        src, "The display showed three 7s in sequence.", "简体中文") == []

    # A real target 7s duration must not enter through the counted-plural path.
    findings = check_number_structure(src, "Wait 7s.", "简体中文")
    assert [item["detected_text"] for item in findings] == ["7"]
