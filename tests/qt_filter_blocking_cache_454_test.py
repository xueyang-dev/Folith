"""「必须处理」筛选复用 ``blocking_items()`` 缓存（#454）。

``filtered_indexes()`` 以前在勾选「必须处理」后直接调用
``adapter.unresolved_blocking``，绕开页头和交付页已经算好的那一份。
同一状态下切换搜索词或审校状态不应再扫一遍；整状态替换和会改到阻断项的
增量（findings / 审校 / 交付 / 修改 / pairs）必须把缓存丢掉重算。

反向可证伪：把 ``filtered_indexes`` 改回直调 ``adapter.unresolved_blocking``，
``test_must_handle_filter_scans_blocking_once_across_search_and_status``
的调用计数会大于 1。
"""
from __future__ import annotations

import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import core
from folith.qt import adapter
from folith.qt.views import STATUS_FILTER_VALUES, WorkbenchView


JOB_ID = "dsh454filt"
# 对照计算必须绕开测试装上的计数包装，否则「未缓存结果」会把自己算进调用次数。
_DIRECT_BLOCKING = adapter.unresolved_blocking


def _finding(segment, *, severity="blocking", resolved=False, **extra):
    item = {
        "finding_id": extra.pop("finding_id", f"f-{segment}-{severity}-{resolved}"),
        "segment_index": segment,
        "severity": severity,
        "status": "resolved" if resolved else "open",
        "resolved": resolved,
        "type": extra.pop("type", "consistency"),
        "reason": extra.pop("reason", "不一致"),
    }
    item.update(extra)
    return item


def _pairs():
    """五段：0/1 是阻断，2 只是建议，3 是空译文的阻断（#1020），4 已解决。"""
    specs = [
        ("甲。", "译文甲", False),
        ("乙。", "译文乙", True),
        ("丙。", "译文丙", False),
        ("丁。", "", False),
        ("戊。", "译文戊", True),
    ]
    return [
        {"source": source, "target": target, "reviewed": reviewed,
         "segment_uid": f"s{index}"}
        for index, (source, target, reviewed) in enumerate(specs)
    ]


def _base_findings():
    return [
        _finding(0, finding_id="f-jia"),
        _finding(1, finding_id="f-yi"),
        _finding(2, severity="info", finding_id="f-bing"),
        _finding(3, invariant_code="empty_target", type="check",
                 finding_id="f-ding", reason="译文为空"),
        _finding(4, resolved=True, finding_id="f-wu"),
        # 没有段号的阻断项不能把任何一行筛进来。
        {"finding_id": "f-doc", "severity": "blocking", "resolved": False,
         "type": "consistency", "reason": "全文"},
    ]


@pytest.fixture()
def bench(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    app = pytest.importorskip("PySide6.QtWidgets").QApplication.instance()
    if app is None:
        from PySide6.QtWidgets import QApplication
        app = QApplication([])
    state = core.new_job_state("filter.docx")
    state["paras"] = [pair["source"] for pair in _pairs()]
    state["pairs"] = _pairs()
    state["p1_done"] = True
    state["p2_done"] = True
    state["findings"] = _base_findings()
    core.save_job_state(JOB_ID, state)
    state = core.load_job_state(JOB_ID)
    rows = adapter.segment_rows(JOB_ID, state)
    view = WorkbenchView()
    view.apply(JOB_ID, state, rows, {}, [])
    app.processEvents()
    yield view, app
    view.close()
    view.deleteLater()
    app.processEvents()


def _expected(state, search="", status="全部", *, only_issues=True):
    """筛选结果的未缓存对照：直接问核心，不经过工作台缓存。"""
    issues = None
    if only_issues:
        issues = {
            int(item["segment_index"])
            for item in _DIRECT_BLOCKING(JOB_ID, state)
            if item.get("segment_index") is not None}
    return list(adapter.core.translation_visible_indexes(
        state, search, STATUS_FILTER_VALUES.get(status, "全部"),
        filter_issues=only_issues, issue_indexes=issues))


def _install_counter(monkeypatch):
    calls = []
    real = adapter.unresolved_blocking

    def counting(job_id, state=None):
        calls.append(job_id)
        return real(job_id, state)

    monkeypatch.setattr(adapter, "unresolved_blocking", counting)
    return calls, real


def _drop_cache(view):
    view._blocking_items_cached = None
    view._blocking_cached = None


def test_must_handle_filter_scans_blocking_once_across_search_and_status(bench, monkeypatch):
    """勾选「必须处理」后，换搜索词、换审校状态、再直接要索引，只扫一次。

    切回 ``filtered_indexes`` 里直调 ``adapter.unresolved_blocking`` 时，
    下面每一次 ``filtered_indexes``（勾选本身就会走两次：可见行 + 空态）
    都会加一，断言 ``len(calls) == 1`` 变红。
    """
    view, app = bench
    calls, _real = _install_counter(monkeypatch)
    _drop_cache(view)

    view.only_issues_box.setChecked(True)
    app.processEvents()
    view.set_search("甲")
    view.set_search("")
    view.set_status_filter("待审校")
    view.set_status_filter("已审校")
    view.set_status_filter("全部")
    for _ in range(3):
        view.filtered_indexes()
    # 页头计数走的是同一份缓存，不能再扫。
    assert view.blocking_count() == len(view.blocking_items())

    assert len(calls) == 1, (
        "同一状态下勾选「必须处理」并切换搜索词/状态筛选，"
        f"unresolved_blocking 只能调用 1 次，实际 {len(calls)} 次。"
        "若筛选改回直调 adapter.unresolved_blocking，这里会大于 1。")
    assert view.filtered_indexes() == _expected(view._state)
    assert view.filtered_indexes() == [0, 1, 3]


def test_filtered_indexes_match_the_uncached_blocking_set(bench):
    """筛出来的段号与不走缓存时完全一致，包括搜索词和审校状态的组合。"""
    view, _app = bench
    view.only_issues_box.setChecked(True)
    cases = [
        ("", "全部", [0, 1, 3]),
        ("甲", "全部", [0]),
        ("乙", "全部", [1]),
        ("", "待审校", [0, 3]),
        ("", "已审校", [1]),
        ("不存在", "全部", []),
    ]
    seen = set()
    for search, status, indexes in cases:
        view.set_search(search)
        view.set_status_filter(status)
        got = view.filtered_indexes()
        assert got == indexes, (search, status, got)
        assert got == _expected(view._state, search, status)
        seen.add(tuple(got))
    assert len(seen) > 1
    # 没勾选时不看阻断项：已解决、建议、空译文降级都不该把行藏起来。
    view.only_issues_box.setChecked(False)
    view.set_search("")
    view.set_status_filter("全部")
    assert view.filtered_indexes() == _expected(view._state, only_issues=False)
    assert view.filtered_indexes() == [0, 1, 2, 3, 4]


def test_apply_replaces_the_blocking_cache(bench, monkeypatch):
    """整状态替换（新的 state 对象走 apply）后，缓存失效并按新 findings 重算。"""
    view, _app = bench
    calls, _real = _install_counter(monkeypatch)
    view.only_issues_box.setChecked(True)
    _drop_cache(view)
    assert view.filtered_indexes() == [0, 1, 3]
    assert len(calls) == 1

    replaced = copy.deepcopy(view._state)
    replaced["findings"] = [
        item for item in replaced["findings"] if item.get("finding_id") != "f-jia"]
    replaced["findings"].append(_finding(2, finding_id="f-bing-block"))
    rows = adapter.segment_rows(JOB_ID, replaced)
    before = len(calls)
    view.apply(JOB_ID, replaced, rows, {}, [])
    assert view._state is replaced
    assert len(calls) > before, "apply 换了状态对象，却没有重算阻断项"
    warmed = len(calls)
    assert view.filtered_indexes() == _expected(replaced)
    assert view.filtered_indexes() == [1, 2, 3]
    assert len(calls) == warmed, "apply 之后的再次筛选不应再扫"


def test_review_and_delivery_deltas_recompute_blocking(bench, monkeypatch):
    """审校 / 交付域的 apply_delta 必须丢掉缓存；无关域不得重扫。"""
    view, _app = bench
    calls, _real = _install_counter(monkeypatch)
    view.only_issues_box.setChecked(True)
    _drop_cache(view)
    assert view.filtered_indexes() == [0, 1, 3]
    warmed = len(calls)
    assert warmed == 1

    # 活动域不动 findings：缓存还在，筛选结果不变。
    assert view.apply_delta(JOB_ID, [], [], domains=("activity",))
    assert view._blocking_items_cached is not None
    assert view.filtered_indexes() == [0, 1, 3]
    assert len(calls) == warmed

    # findings 走 review 域（state_feed 里 extend findings → review/followup）。
    view._state["findings"].append(_finding(2, finding_id="f-bing-block"))
    assert view.apply_delta(JOB_ID, [], [], domains=("review",))
    assert view._blocking_items_cached is None
    assert view.filtered_indexes() == _expected(view._state)
    assert view.filtered_indexes() == [0, 1, 2, 3]
    assert len(calls) == warmed + 1
    warmed = len(calls)

    # 再走一次 followup（findings 的另一个域）确认同样失效。
    view._state["findings"].append(_finding(4, finding_id="f-wu-again"))
    assert view.apply_delta(JOB_ID, [], [], domains=("followup",))
    assert view.filtered_indexes() == [0, 1, 2, 3, 4]
    assert len(calls) == warmed + 1
    warmed = len(calls)

    # 交付域：把段 0 标成已解决，筛选必须立刻丢掉它。
    for item in view._state["findings"]:
        if item.get("finding_id") == "f-jia":
            item["resolved"] = True
            item["status"] = "resolved"
    assert view.apply_delta(JOB_ID, [], [], domains=("delivery",))
    assert view._blocking_items_cached is None
    assert view.filtered_indexes() == _expected(view._state)
    assert 0 not in view.filtered_indexes()
    assert view.filtered_indexes() == [1, 2, 3, 4]
    assert len(calls) == warmed + 1

    # 只有计数（has_blocking）而域是 stage 时，同样不能留着旧列表。
    warmed = len(calls)
    for item in view._state["findings"]:
        if item.get("finding_id") == "f-yi":
            item["resolved"] = True
            item["status"] = "resolved"
    assert view.apply_delta(JOB_ID, [], [], domains=("stage",),
                            counters={"has_blocking": True})
    assert view.filtered_indexes() == _expected(view._state)
    assert 1 not in view.filtered_indexes()
    assert len(calls) == warmed + 1


def test_pair_and_edit_deltas_recompute_blocking(bench, monkeypatch):
    """pairs / 人工修改会改变空译文阻断，缓存不能继续把段 3 留在旧集合。"""
    view, _app = bench
    calls, _real = _install_counter(monkeypatch)
    view.only_issues_box.setChecked(True)
    _drop_cache(view)
    assert 3 in view.filtered_indexes()
    assert view.filtered_indexes() == [0, 1, 3]
    warmed = len(calls)

    # 只声明 rows 域、不带行：清空段 2 后，新的空译文阻断必须进入集合。
    view._state["pairs"][2]["target"] = ""
    assert view.apply_delta(JOB_ID, [], [], domains=("rows",))
    assert view._blocking_items_cached is None
    assert view.filtered_indexes() == _expected(view._state)
    assert view.filtered_indexes() == [0, 1, 2, 3]
    assert len(calls) == warmed + 1

    # 再填回段 2，并走「变更行」而不是 review/delivery 域（人工修改的增量形状）。
    warmed = len(calls)
    view._state["pairs"][2]["target"] = "译文丙"
    view._state["pairs"][2]["human_edited"] = True
    edited = adapter.segment_rows(JOB_ID, view._state)[2]
    assert view.apply_delta(JOB_ID, [edited], [2], domains=("activity",))
    assert 2 not in view.filtered_indexes()
    assert view.filtered_indexes() == _expected(view._state)
    assert view.filtered_indexes() == [0, 1, 3]
    assert len(calls) == warmed + 1
