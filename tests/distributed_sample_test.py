"""#672 point 4 · ``distributed_sample`` must sample a real tail window.

The old edge formula ``round(i * (n - 1) / (k - 1))`` ends at ``n - 1`` and the
collector only walked *forward*, so the last window had ``start == end == n - 1``
and contributed a single segment instead of ``chars_per_window`` characters.
Both ``profile_document`` and ``extract_auto_terms_v2`` sample through this
function, so the book's ending was effectively invisible to them.

The tests below use a realistic budget (2500 chars, the production default) on a
500+ segment book -- a tiny budget hides the bug, which is why the existing
coverage in ``terminology_governance_test.py`` did not catch it.
"""
from __future__ import annotations

import pytest

from folith import document_profile
from folith.document_profile import distributed_sample

BUDGET = document_profile.DEFAULT_CHARS_PER_WINDOW


def _book(count: int, chars: int = 160):
    # ~160 characters per paragraph, so a 2500-char window spans ~16 segments.
    filler = "这是一段用于测试采样窗口覆盖情况的正文。"
    repeats = max(1, chars // len(filler))
    return [f"第{index}段：" + filler * repeats for index in range(count)]


def test_tail_window_is_a_full_budget_window_at_the_end_of_the_book():
    paragraphs = _book(500)
    windows = distributed_sample(paragraphs, n_windows=3, chars_per_window=BUDGET)

    assert len(windows) == 3
    tail = windows[-1]
    assert tail["end_segment"] == len(paragraphs) - 1, "必须覆盖最后一段"
    assert tail["start_segment"] < tail["end_segment"], "尾窗不能只有 1 段"
    assert len(tail["text"]) >= BUDGET, "尾窗应凑满字符预算"
    # The whole point: the old implementation produced exactly one segment here.
    assert tail["end_segment"] - tail["start_segment"] + 1 > 1


def test_head_middle_and_tail_cover_the_three_regions():
    paragraphs = _book(500)
    windows = distributed_sample(paragraphs, n_windows=3, chars_per_window=BUDGET)
    head, middle, tail = windows

    assert head["start_segment"] == 0, "必须覆盖开头"
    assert middle["start_segment"] > head["end_segment"], "中窗在首窗之后"
    assert tail["start_segment"] > middle["end_segment"], "尾窗在中窗之后"
    middle_position = middle["start_segment"] / (len(paragraphs) - 1)
    assert 0.4 <= middle_position <= 0.6, middle_position


def test_windows_do_not_overlap_and_stay_in_document_order():
    paragraphs = _book(500)
    windows = distributed_sample(paragraphs, n_windows=5, chars_per_window=BUDGET)
    spans = [(window["start_segment"], window["end_segment"]) for window in windows]
    for index in range(len(spans) - 1):
        assert spans[index][1] < spans[index + 1][0], spans
    longest = max(len(paragraph) for paragraph in paragraphs)
    for window in windows:
        assert window["text"]
        # The collector stops once it has *reached* the budget, so the last
        # paragraph may overshoot it; the newlines joining the window add a
        # little more.
        assert len(window["text"]) <= BUDGET + longest + 64


def test_tail_text_is_the_tail_in_document_order():
    paragraphs = [f"SEG-{index} " + "x" * 150 for index in range(300)]
    tail = distributed_sample(paragraphs, n_windows=3, chars_per_window=BUDGET)[-1]
    lines = tail["text"].splitlines()
    assert len(lines) > 1, "the tail window must span more than one segment"
    assert lines[-1].startswith(f"SEG-{len(paragraphs) - 1} ")
    # Collected backwards, emitted forwards: the first line is the earliest
    # segment of the window, not the last one collected.
    assert lines[0].startswith(f"SEG-{tail['start_segment']} ")


def test_small_books_still_degenerate_to_one_window():
    assert distributed_sample([]) == []
    two = distributed_sample(["a", "b"])
    assert len(two) == 1
    assert (two[0]["start_segment"], two[0]["end_segment"]) == (0, 1)
    assert two[0]["text"] == "a\nb"


@pytest.mark.parametrize("windows", [1, 2, 3, 5, 8])
def test_every_window_count_produces_a_usable_sample(windows):
    paragraphs = _book(240)
    sample = distributed_sample(paragraphs, n_windows=windows,
                                chars_per_window=BUDGET)
    assert len(sample) == windows
    assert sample[0]["start_segment"] == 0
    if windows > 1:
        assert sample[-1]["end_segment"] == len(paragraphs) - 1
    assert all(window["text"] for window in sample)


def test_a_single_window_keeps_the_head_shape():
    """One window has no "middle/tail" claim; it must not silently become the tail."""
    paragraphs = _book(200)
    sample = distributed_sample(paragraphs, n_windows=1, chars_per_window=BUDGET)
    assert len(sample) == 1
    assert sample[0]["start_segment"] == 0


def test_the_sampler_is_deterministic():
    paragraphs = _book(500)
    first = distributed_sample(paragraphs, n_windows=3, chars_per_window=BUDGET)
    second = distributed_sample(paragraphs, n_windows=3, chars_per_window=BUDGET)
    assert first == second
