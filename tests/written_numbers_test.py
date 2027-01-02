"""Numbers written in words, or in German notation, keep their value."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith.engine.glossary_checks import check_token_structure  # noqa: E402
from folith.engine.written_numbers import han_to_digits, is_german  # noqa: E402


def _lost(source, target, language="简体中文"):
    return [item["detected_text"] for item in
            check_token_structure(source, target, language)
            if item.get("kind") in ("number", "unit")]


@pytest.mark.parametrize("text,digits", [
    ("三千五百", "3500"), ("三千零五", "3005"), ("三千五", "3500"), ("两万三", "23000"),
    ("十二", "12"), ("二十", "20"), ("一百零八", "108"), ("一九九五", "1995"),
    ("二〇二四", "2024"), ("三万五千", "35000"), ("两百万", "2000000"),
    ("一亿两千万", "120000000"), ("一万亿", "1000000000000"), ("5千", "5000"),
    ("三点一四", "3.14"), ("百分之五十", "50%"), ("两年半", "2.5年"), ("一个半", "1.5个"),
])
def test_reads_one_number(text, digits):
    assert han_to_digits(text).strip() == digits


@pytest.mark.parametrize("text", ["一样", "十分", "千万别去", "三五个人", "万一", "七八天", "亿万"])
def test_ordinary_words_are_left_alone(text):
    assert han_to_digits(text) == text


@pytest.mark.parametrize("source,target", [
    ("There are 3,500 sheep.", "有三千五百只羊。"),
    ("There are 12 sheep.", "有十二只羊。"),
    ("About 5,000 people came.", "来了5千人。"),
    ("About 3,200 people came.", "来了三千多人。"),
    ("About 3,200 people came.", "来了3000多人。"),
    ("There are 2 million people.", "有两百万人。"),
    ("It cost $5 million.", "花费了五百万美元。"),
    ("Half of it, 50%, was lost.", "其中百分之五十丢失了。"),
    ("He walked 5 km.", "他走了五公里。"),
    ("Das Dorf hat 1.000 Einwohner und 3.500 Schafe.", "这个村子有1000名居民和3500只羊。"),
    ("Das Dorf hat 1.000 Einwohner und 3.500 Schafe.", "这个村子有一千名居民和三千五百只羊。"),
    ("Rund 2.000.000 Menschen leben in der Stadt.", "约有两百万人住在这座城市。"),
    ("Nach 2,5 Jahren kam der Mann zurück.", "2.5年后那人回来了。"),
    ("Nach 2,5 Jahren kam der Mann zurück.", "两年半后那人回来了。"),
    ("Das kostet 1 Billion Euro.", "这要花费1万亿欧元。"),
])
def test_same_value_is_not_reported(source, target):
    assert _lost(source, target) == []


@pytest.mark.parametrize("source,target", [
    ("There are 3,500 sheep.", "有三千只羊。"),
    ("About 3,200 people came.", "来了四千多人。"),
    ("About 5,000 people came.", "来了5万人。"),
    ("There are 12 sheep and 12 cows.", "有十二只羊和一些牛。"),
    ("It cost $5 million.", "花费了五十万美元。"),
    ("He rang 1 bell.", "他和往常一样摇了铃。"),
    ("Das kostet 1 Billion Euro.", "这要花费10亿欧元。"),
    ("Das Dorf hat 1.000 Einwohner und viele Schafe.", "这个村子有100名居民和许多羊。"),
    ("Nach 2,5 Jahren kam der Mann zurück.", "25年后那人回来了。"),
])
def test_changed_value_is_still_reported(source, target):
    assert _lost(source, target)


def test_english_decimals_are_not_read_as_german():
    assert not is_german("The ratio was 1.000 and the file was saved.")
    assert _lost("The ratio was 1.000 in the test.", "测试中的比值为1000。")


def test_korean_magnitude():
    assert _lost("About 30,000 people came.", "약 3만 명이 왔다.", "한국어") == []
