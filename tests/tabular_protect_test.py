"""Deterministic placeholder, variable, and tag protection tests (#1098)."""
from __future__ import annotations

import json
import re

import pytest

from folith.tabular import protect

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_ascii_codes_only(result: dict, *, allowed_tokens: tuple[str, ...] = ()) -> None:
    """Verify compare() output contains only ASCII codes/positions and token strings (no Chinese prose)."""
    for bucket in ("missing", "extra", "malformed"):
        for item in result[bucket]:
            assert not _CJK_RE.search(item["code"]), item
            assert not _CJK_RE.search(item["kind"]), item
            assert isinstance(item["start"], int) and isinstance(item["end"], int)
            if item["token"] not in allowed_tokens:
                assert not _CJK_RE.search(item["token"]), item


@pytest.mark.parametrize(
    ("label", "fmt", "source", "valid_target", "missing_target", "broken_target"),
    [
        (
            "brace_named",
            "json",
            "Hello {name}!",
            "你好 {name}！",
            "你好！",
            "你好 {name！",
        ),
        (
            "brace_index",
            "json",
            "Item {0} of {1}",
            "第 {1} 项中的 {0}",
            "第 {1} 项",
            "第 {0 项中的 {1}",
        ),
        (
            "brace_format_spec",
            "json",
            "Total: {0:N2}",
            "总计：{0:N2}",
            "总计：",
            "总计：{0:N2",
        ),
        (
            "printf_s",
            "po",
            "Welcome %s",
            "欢迎 %s",
            "欢迎",
            "欢迎 %(s)",
        ),
        (
            "printf_d",
            "po",
            "Found %d items",
            "找到 %d 个项目",
            "找到多个项目",
            "找到 %1$ 个项目",
        ),
        (
            "printf_indexed",
            "po",
            "%1$s has %2$d apples",
            "%2$d 个苹果属于 %1$s",
            "%1$s 有苹果",
            "%1$ 有 %2$d 个苹果",
        ),
        (
            "printf_named",
            "po",
            "User %(name)s logged in",
            "用户 %(name)s 已登录",
            "用户已登录",
            "用户 %(name) 已登录",
        ),
        (
            "printf_escape",
            "po",
            "Progress: %d%%",
            "进度：%d%%",
            "进度：%d",
            "进度：%(d) %",
        ),
        (
            "dollar_var",
            "yaml",
            "Hello $name",
            "你好 $name",
            "你好",
            "你好 ${name",
        ),
        (
            "dollar_brace",
            "yaml",
            "Hello ${name}",
            "你好 ${name}",
            "你好",
            "你好 ${name",
        ),
        (
            "mustache",
            "yaml",
            "Welcome {{name}}",
            "欢迎 {{ name }}",
            "欢迎",
            "欢迎 {{name}",
        ),
        (
            "renpy_var",
            "rpy",
            "Hello [name]!",
            "你好 [name]！",
            "你好！",
            "你好 [name！",
        ),
        (
            "renpy_tag",
            "rpy",
            "Press {b}Start{/b} now.",
            "请按 {b}开始{/b}。",
            "请按开始。",
            "请按 {b}开始。",
        ),
        (
            "html_color_tag",
            "csv",
            "Deal <color=#fff>50</color> damage.",
            "造成 <color=#fff>50</color> 点伤害。",
            "造成 50 点伤害。",
            "造成 <color=#fff>50 点伤害。",
        ),
        (
            "html_br_tag",
            "csv",
            "Line one<br>Line two",
            "第一行<br>第二行",
            "第一行第二行",
            "第一行<br第二行",
        ),
        (
            "literal_escape_newline",
            "json",
            r"First\nSecond",
            r"第一行\n第二行",
            "第一行第二行",
            r"第一行\n第二行\t",
        ),
        (
            "icu_plural",
            "json",
            "{count, plural, one {1 file} other {# files}}",
            "{count, plural, one {1 个文件} other {# 个文件}}",
            "多个文件",
            "{count, plural, one {1 个文件} 其他 {# 个文件}}",
        ),
    ],
)
def test_every_placeholder_category_valid_missing_and_broken(
    label: str,
    fmt: str,
    source: str,
    valid_target: str,
    missing_target: str,
    broken_target: str,
):
    tokens = protect.extract(source, fmt)
    assert tokens, f"{label}: extract should find at least one token"

    ok_res = protect.compare(source, valid_target, fmt)
    assert ok_res["ok"] is True, f"{label}: valid target failed: {ok_res}"
    _assert_ascii_codes_only(ok_res)

    miss_res = protect.compare(source, missing_target, fmt)
    assert miss_res["ok"] is False, f"{label}: missing target should fail"
    assert miss_res["missing"], f"{label}: missing list should be non-empty: {miss_res}"
    _assert_ascii_codes_only(miss_res)

    broken_res = protect.compare(source, broken_target, fmt)
    assert broken_res["ok"] is False, f"{label}: broken target should fail"
    assert broken_res["malformed"] or broken_res["extra"], f"{label}: broken target should report malformed/extra: {broken_res}"


def test_reordering_rules_named_indexed_allowed_but_positional_printf_forbidden():
    # Named / indexed variables CAN be reordered freely
    assert protect.compare("{first} met {second}", "{second} 遇到了 {first}", "json")["ok"] is True
    assert protect.compare("{0} met {1}", "{1} 遇到了 {0}", "json")["ok"] is True
    assert protect.compare("%1$s got %2$d", "%2$d 属于 %1$s", "po")["ok"] is True
    assert protect.compare("%(a)s then %(b)d", "%(b)d 然后 %(a)s", "po")["ok"] is True
    assert protect.compare("$first and ${second}", "${second} 和 $first", "yaml")["ok"] is True

    # Unindexed printf (%s, %d) CANNOT swap order
    swapped = protect.compare("Player %s scored %d", "得了 %d 分的是 %s", "po")
    assert swapped["ok"] is False
    assert any(item["code"] == "positional_order_changed" for item in swapped["malformed"])
    _assert_ascii_codes_only(swapped)

    # Same order passes
    kept = protect.compare("Player %s scored %d", "玩家 %s 得了 %d 分", "po")
    assert kept["ok"] is True


def test_paired_tag_nesting_and_balance():
    # HTML improper nesting <b><i>...</b></i>
    bad_nest = protect.compare(
        "<color=#fff><b>Alert</b></color>",
        "<color=#fff><b>警告</color></b>",
        "csv",
    )
    assert bad_nest["ok"] is False
    assert any(item["code"] == "tag_nesting" for item in bad_nest["malformed"])
    _assert_ascii_codes_only(bad_nest)

    # Ren'Py improper nesting {b}{i}...{/b}{/i}
    bad_rpy_nest = protect.compare(
        "{b}{i}Hero{/i}{/b}",
        "{b}{i}英雄{/b}{/i}",
        "rpy",
    )
    assert bad_rpy_nest["ok"] is False
    assert any(item["code"] == "tag_nesting" for item in bad_rpy_nest["malformed"])

    # Unmatched closing tag
    extra_close = protect.compare("Hello", "你好</color>", "csv")
    assert extra_close["ok"] is False
    assert any(item["code"] == "tag_unmatched_close" for item in extra_close["malformed"])


def test_low_false_positives_for_percentages_currency_comparisons_and_brackets():
    # 1. "100% sure" -> NOT a variable
    assert protect.extract("I am 100% sure about this.", "json") == []
    assert protect.compare("I am 100% sure about this.", "我百分之百确定。", "json")["ok"] is True

    # 2. "50% discount" -> NOT a variable
    assert protect.extract("Get a 50% discount today!", "po") == []
    assert protect.compare("Get a 50% discount today!", "今天享五折优惠！", "po")["ok"] is True

    # 3. "$5" -> NOT a variable
    assert protect.extract("Only $5 per month.", "yaml") == []
    assert protect.compare("Only $5 per month.", "每月仅需 5 美元。", "yaml")["ok"] is True

    # 4. "a < b" -> NOT a tag
    assert protect.extract("Ensure a < b and c > d.", "csv") == []
    assert protect.compare("Ensure a < b and c > d.", "请确保 a 小于 b 且 c 大于 d。", "csv")["ok"] is True

    # 5. "[sic]" -> NOT a variable outside Ren'Py, IS a variable in Ren'Py
    assert protect.extract("He wrote 'recieve' [sic] in the letter.", "json") == []
    assert protect.extract("He wrote 'recieve' [sic] in the letter.", "csv") == []
    assert protect.compare("He wrote 'recieve' [sic].", "他写道“recieve”（原文如此）。", "json")["ok"] is True
    rpy_tokens = protect.extract("Hello [sic]!", "rpy")
    assert len(rpy_tokens) == 1 and rpy_tokens[0].kind == "renpy_var" and rpy_tokens[0].text == "[sic]"


def test_icu_nested_variable_and_strip_protected_helper():
    src = "{count, plural, one {Hello {name}, 1 item} other {Hello {name}, # items}}"
    tgt_ok = "{count, plural, one {你好 {name}，1 件} other {你好 {name}，# 件}}"
    tgt_miss_inner = "{count, plural, one {你好，1 件} other {你好 {name}，# 件}}"
    assert protect.compare(src, tgt_ok, "json")["ok"] is True
    res_miss = protect.compare(src, tgt_miss_inner, "json")
    assert res_miss["ok"] is False
    assert any(m["token"] == "{name}" for m in res_miss["missing"])

    # strip_protected removes variables/tags cleanly while keeping translatable prose
    assert protect.strip_protected("Hello <color=#fff>{name}</color>!", "csv") == "Hello !"
    assert protect.strip_protected("Press {b}[hero]{/b}!", "rpy") == "Press !"
    # Ensure compare output is pure JSON-serializable without Chinese explanations
    dumped = json.dumps(res_miss, ensure_ascii=False)
    assert not _CJK_RE.search(dumped)


def test_icu_plural_branch_count_varies_by_language_and_select_stays_exact():
    # 1. English plural (one + other) -> Chinese (other only): VALID!
    src_en = "{count, plural, one {# file} other {# files}}"
    tgt_zh = "{count, plural, other {# 个文件}}"
    assert protect.compare(src_en, tgt_zh, "json")["ok"] is True

    # 2. English plural with nested variable -> Chinese (other only) keeping {name}: VALID!
    src_en_var = "{count, plural, one {Hello {name}, 1 file} other {Hello {name}, # files}}"
    tgt_zh_var_ok = "{count, plural, other {你好 {name}，# 个文件}}"
    tgt_zh_var_miss = "{count, plural, other {你好，# 个文件}}"
    assert protect.compare(src_en_var, tgt_zh_var_ok, "json")["ok"] is True
    assert protect.compare(src_en_var, tgt_zh_var_miss, "json")["ok"] is False

    # 3. English plural -> Russian (one, few, many, other): VALID!
    tgt_ru = "{count, plural, one {# файл} few {# файла} many {# файлов} other {# файлов}}"
    assert protect.compare(src_en, tgt_ru, "json")["ok"] is True

    # 4. Exact numeric branches (=0, =1) MUST be preserved even when 'one' is omitted in Chinese
    src_exact = "{count, plural, =0 {No files} =1 {One file} one {# file} other {# files}}"
    tgt_exact_ok = "{count, plural, =0 {没有文件} =1 {1 个文件} other {# 个文件}}"
    tgt_exact_drop = "{count, plural, =0 {没有文件} other {# 个文件}}"
    assert protect.compare(src_exact, tgt_exact_ok, "json")["ok"] is True
    assert protect.compare(src_exact, tgt_exact_drop, "json")["ok"] is False

    # 5. selectordinal also allows language-specific keyword sets while requiring 'other' and exact '=N'
    src_ord = "{n, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}"
    tgt_ord_zh = "{n, selectordinal, other {第 # 名}}"
    assert protect.compare(src_ord, tgt_ord_zh, "json")["ok"] is True

    # 6. Missing 'other' or illegal keyword name MUST fail
    assert protect.compare(src_en, "{count, plural, one {# 个文件}}", "json")["ok"] is False
    assert protect.compare(src_en, "{count, plural, bogus {# 个} other {# 个}}", "json")["ok"] is False

    # 7. select branches MUST match completely
    src_sel = "{gender, select, male {He} female {She} other {They}}"
    tgt_sel_ok = "{gender, select, male {他} female {她} other {他们}}"
    tgt_sel_drop = "{gender, select, male {他} other {他们}}"
    assert protect.compare(src_sel, tgt_sel_ok, "json")["ok"] is True
    assert protect.compare(src_sel, tgt_sel_drop, "json")["ok"] is False


def test_comparison_without_spaces_is_not_treated_as_html_tag():
    # Director review: a<b and c>d must NOT be treated as an HTML tag
    assert protect.extract("if a<b and c>d then ok", "csv") == []
    assert protect.compare("if a<b and c>d then ok", "如果 a<b 且 c>d 则通过", "csv")["ok"] is True

    # Real tags (<color=#fff>, <br/>, <a href="x">) still recognized normally
    tags = [t.text for t in protect.extract('<color=#fff>Hi</color><br/><a href="x">go</a>', "csv")]
    assert tags == ["<color=#fff>", "</color>", "<br/>", '<a href="x">', "</a>"]
