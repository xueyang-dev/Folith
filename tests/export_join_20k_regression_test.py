"""#630 · 2 万段量级的导出拼接回归（合成数据）。

用户在一本约 22k 段的英译中小说上发现：只导出译文时，句末标点后面多出半角空格
（`（完） .`），而双语导出没有；硬换行留下的孤行 `"."` 段落会以 `" ."` 的形式
漏进译文。原因是 `_join_targets` 只在「上一段以 CJK/句末标点结尾、下一段以 CJK
开头」时才不插空格，右侧是闭合标点（`U+FF09`、`U+201D`、`U+300D`、ASCII `.`）
的情况没有覆盖。

这些用例不联网、也不建 2 万段 DOCX（那要几十秒），而是直接驱动三条导出路径
（EPUB、DOCX 回写、`engine/document_export`）共用的 `_join_targets`：三处都用
同一个函数拼接同一段多片段译文，拼接规则修好，三条路径一起修好。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.epub import _join_targets  # noqa: E402

#: 报告里实际出现的形状：闭合括号/引号后面跟孤行 "." 或右引号。
CLOSING_CASES = [
    ("（完）", "."),          # U+FF09 全角右括号
    ("他说。", "”"),          # U+201D 右双引号
    ("「结束」", "."),        # U+300D 右角括号
    ("（完）", "……"),
]


@pytest.mark.parametrize("left,right", CLOSING_CASES)
def test_closing_punctuation_never_takes_a_blank(left, right):
    joined = _join_targets([left, right])
    assert joined == left + right, joined
    assert " ." not in joined
    assert " ”" not in joined


def test_an_orphan_fragment_is_attached_and_never_duplicated():
    # 孤行 "." 接在已经有句号的句子后面：不重复，也不加空格。
    assert _join_targets(["第一段。", "."]) == "第一段。"
    assert _join_targets(["第一段", "."]) == "第一段."
    assert _join_targets(["甲。", "……"]) == "甲。……"
    # "）" 不是句末：后面那个 "." 是句子自己的句号，保留并直接贴上。
    assert _join_targets(["（完）", "."]) == "（完）."


def test_shared_but_not_duplicated_punctuation_survives():
    """相邻片段共享标点、但并不重复时，不能整段丢掉（CX-44）。"""
    assert _join_targets(["等等…", "…"]) == "等等……"
    assert _join_targets(["他说……", "……”"]) == "他说…………”"
    assert _join_targets(["【注】", "】"]) == "【注】】"
    # 只有「句末标点后面又跟一个孤立 ASCII 句号」才按重复丢弃。
    assert _join_targets(["他说。", "."]) == "他说。"
    assert _join_targets(["甲。", "。"]) == "甲。。"


def test_english_segments_still_keep_their_space():
    # 回归面：英文段落之间的空格不能因为这条规则被吃掉。
    assert _join_targets(["scared.”", "“Hi"]) == "scared.” “Hi"
    assert _join_targets(["one sentence.", "Another"]) == "one sentence. Another"


def _synthetic_paragraphs(count: int):
    """约 2 万段：每段 1–3 个片段，混入孤行 "."、全角括号与右引号结尾。"""
    paragraphs = []
    expected = []
    for index in range(count):
        kind = index % 5
        if kind == 0:
            parts = ["第 %d 段正文发颤。" % index, "."]
            expected.append("第 %d 段正文发颤。" % index)
        elif kind == 1:
            parts = ["（第 %d 段结束）" % index, "."]
            expected.append("（第 %d 段结束）." % index)
        elif kind == 2:
            parts = ["他说：", "“走吧。”"]
            expected.append("他说：“走吧。”")
        elif kind == 3:
            parts = ["第一句。", "「第二句」", "."]
            expected.append("第一句。「第二句」.")
        else:
            parts = ["普通段落 %d。" % index]
            expected.append("普通段落 %d。" % index)
        paragraphs.append(parts)
    return paragraphs, expected


def test_twenty_thousand_paragraph_join_has_no_stray_space_or_orphan():
    parts_by_paragraph, expected = _synthetic_paragraphs(20_000)
    started = time.monotonic()
    joined = [_join_targets(parts) for parts in parts_by_paragraph]
    elapsed = time.monotonic() - started

    assert joined == expected
    for text in joined:
        assert " ." not in text, text
        assert " 。" not in text, text
        assert text.strip() != ".", "孤行句号漏进了导出"
    # 拼接是线性扫描；给它一个宽松上限，防止哪天退化成逐段重扫整串。
    assert elapsed < 10.0, f"{elapsed:.1f}s for 20k paragraphs"
