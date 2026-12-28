"""审校页：发现项必须能由人处置，且处置真的影响交付门禁。

之前 Qt 工作台只在检查器里只读地列出发现项，一条误报就能永远挡住交付。这里钉住：

* 队列来自 ``folith.workbench_view``（与旧界面同一份投影，不另写规则）；
* "确认已解决"/"保留当前译文"走核心的人工决定路径，发现项随之消失、门禁放行，
  并留下人工记录；
* "暂存为候选"只生成候选（正文与发现项都不动），采用走同一套版本校验；
* 面板按钮的显示规则：不需要人工决定的纯建议不给"确认已解决"，来源质量项只给
  "确认原文并重新翻译"，且必须勾选并写依据才可点。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith import delivery  # noqa: E402
from folith.qt import adapter  # noqa: E402


def _finding(**overrides):
    base = {"segment_index": 0, "type": "check", "severity": "blocking",
            "category": "format_integrity", "summary": "占位符未被保留",
            "source_span": "%s", "target_span": None,
            "explanation": "原文包含必须保留的占位符，但当前译文中没有找到它。",
            "recommendation": "补回占位符后重新检查格式完整性。",
            "detector": "Deterministic QA", "diagnostic_version": 1,
            "reason": "占位符丢失"}
    base.update(overrides)
    return base


@pytest.fixture()
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "reviewpanel0000001"
    state = core.new_job_state("review-panel.docx")
    state.update(
        p1_done=True, p2_done=True,
        paras=["Hello %s", "Second"],
        pairs=[{"source": "Hello %s", "target": "你好"},
               {"source": "Second", "target": "第二"}],
        findings=[
            _finding(),
            _finding(segment_index=1, severity="actionable",
                     summary="译文可以更自然", suggested_target="第二段（建议）",
                     reason="措辞"),
        ],
    )
    core.save_job_state(job_id, state)
    return job_id


def _open_ids(job_id):
    state = adapter.load_state(job_id)
    return {delivery.finding_id(item) for item in state.get("findings") or []
            if not item.get("resolved")}


def test_queue_lists_the_findings_the_gate_counts(job):
    view = adapter.review_queue(job)
    kinds = [item["kind"] for item in view["queue_items"]]
    assert kinds.count("finding") >= 2
    blocking = [item for item in view["queue_items"]
                if item.get("severity") == "blocking"]
    assert blocking and blocking[0]["segment_index"] == 0
    # 队列里的标识就是核心用来记录决定的标识
    assert blocking[0]["finding_id"] in _open_ids(job)


def test_confirming_a_finding_removes_it_and_records_a_human_action(job):
    item = next(i for i in adapter.review_queue(job)["queue_items"]
                if i.get("severity") == "blocking")
    assert adapter.unresolved_blocking(job)
    adapter.resolve_findings(job, [item["finding_id"]], adapter.RESOLVE_CONFIRMED,
                             "人工核对：占位符在原文页脚")
    assert item["finding_id"] not in _open_ids(job)
    assert not adapter.unresolved_blocking(job), "已解决的阻断项不能继续挡交付"
    actions = adapter.load_state(job).get("human_actions") or []
    assert any(a.get("finding_id") == item["finding_id"]
               and a.get("action") == "human_fixed"
               and a.get("note") == "人工核对：占位符在原文页脚" for a in actions)


def test_preserving_the_translation_is_recorded_as_such(job):
    item = next(i for i in adapter.review_queue(job)["queue_items"]
                if i.get("severity") == "blocking")
    adapter.resolve_findings(job, [item["finding_id"]], adapter.RESOLVE_PRESERVED)
    actions = adapter.load_state(job).get("human_actions") or []
    assert any(a.get("action") == "preserved"
               and a.get("finding_id") == item["finding_id"] for a in actions)


def test_confirming_the_problem_exists_keeps_it_open(job):
    """确认问题存在 ≠ 确认已解决：决定被记下，问题仍待处理、仍挡交付、正文不变。"""
    item = next(i for i in adapter.review_queue(job)["queue_items"]
                if i.get("severity") == "blocking")
    before = adapter.load_state(job)
    adapter.resolve_findings(job, [item["finding_id"]],
                             adapter.RESOLVE_CONFIRMED_OPEN, "确实丢了占位符")
    state = adapter.load_state(job)
    assert item["finding_id"] in _open_ids(job), "确认存在不能让问题消失"
    assert adapter.unresolved_blocking(job), "问题仍待修订，门禁照旧拦着"
    # 交付状态由存盘时的重算决定（夹具里存的是旧值 "draft"）；关键是它仍在
    # review_required——确认存在不推进交付。
    assert state["delivery_status"] == "review_required"
    actions = state.get("human_actions") or []
    confirmed = [a for a in actions
                 if a.get("finding_id") == item["finding_id"]
                 and a.get("action") == "confirmed_open"]
    assert confirmed and confirmed[0]["record_type"] == "finding_confirmation"
    assert confirmed[0]["note"] == "确实丢了占位符"
    assert not any(a.get("action") == "human_fixed" for a in actions), \
        "确认有问题不能顺手记成已修复"
    assert state["pairs"][0]["target"] == before["pairs"][0]["target"]


def test_unknown_action_and_missing_identity_are_refused(job):
    with pytest.raises(adapter.AdapterError):
        adapter.resolve_findings(job, ["x"], "delete_everything")
    with pytest.raises(adapter.AdapterError):
        adapter.resolve_findings(job, [""], adapter.RESOLVE_CONFIRMED)


def test_staging_a_suggestion_leaves_the_translation_and_the_finding_alone(job):
    """审校建议先落候选：正文不动、发现项不关；采用是另一个显式动作。"""
    item = next(i for i in adapter.review_queue(job)["queue_items"]
                if i.get("suggested_target"))
    result = adapter.apply_suggested_translation(job, item, "采用建议")
    state = adapter.load_state(job)
    assert result["index"] == 1
    assert state["pairs"][1]["target"] == "第二", "生成候选不能改正文"
    assert item["finding_id"] in _open_ids(job), "暂存建议不等于解决问题"
    created = result["created"]
    assert created and created[0]["origin"] == "review_suggestion"
    assert created[0]["status"] == "pending"
    assert created[0]["candidate_target"] == "第二段（建议）"

    adopted = adapter.adopt_candidate(job, created[0]["candidate_id"])
    assert adopted["committed"] and adopted["changed_text"]
    state = adapter.load_state(job)
    assert state["pairs"][1]["target"] == "第二段（建议）"
    assert state["pairs"][1]["target_provenance"] == "candidate_adopted"
    # 决定与文本变更分离：采用建议不替人把发现项标成已解决。
    assert item["finding_id"] in _open_ids(job)


def test_applying_without_a_suggestion_is_refused(job):
    item = next(i for i in adapter.review_queue(job)["queue_items"]
                if not i.get("suggested_target"))
    with pytest.raises(adapter.AdapterError):
        adapter.apply_suggested_translation(job, item)


def test_source_confirmation_requires_a_written_basis(job):
    with pytest.raises(adapter.AdapterError):
        adapter.confirm_source_segment(job, 0, "   ")


# ---------------------------------------------------------------- 面板 --------

@pytest.fixture()
def panel(qtbot_free_app):
    from folith.qt.review_panel import ReviewPanel

    return ReviewPanel()


@pytest.fixture(scope="module")
def qtbot_free_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _view(*items):
    return {"queue_items": list(items),
            "filter_counts": {"all": len(items), "pending": len(items)},
            "readiness": {"label": "待审校", "detail": "有未处理项"}}


def _item(**overrides):
    base = {"id": "finding:a", "kind": "finding", "filter_group": "pending",
            "priority": 2, "segment_index": 0, "finding_id": "a",
            "core_finding": False, "requires_human_confirmation": False,
            "decidable": True, "severity": "blocking", "severity_label": "必须处理",
            "title": "第 1 段 · x", "summary": "问题", "suggested_target": "",
            "finding_type": "check"}
    base.update(overrides)
    return base


def test_panel_offers_decisions_for_a_decidable_finding(panel):
    panel.apply(_view(_item()))
    # 窄的时候这两个收在底栏的「···」里，仍然能用。
    assert not panel.confirm_button.isHidden() and panel.confirm_button.isEnabled()
    assert not panel.preserve_button.isHidden() and panel.preserve_button.isEnabled()
    assert not panel.apply_button.isVisibleTo(panel)
    assert not panel.confirm_source_button.isVisibleTo(panel)


def test_panel_separates_confirm_exists_from_confirm_resolved(panel):
    """两个决定必须分成两个入口：一个说"问题是真的"，一个说"已经改好了"。

    「确认问题存在」用得少，收在底栏的「···」里；它仍然是能用的独立操作。
    """
    panel.apply(_view(_item()))
    assert not panel.open_button.isHidden() and panel.open_button.isEnabled()
    assert panel.action_bar.overflow.holds(panel.open_button)
    assert panel.action_bar.more_button.isVisibleTo(panel)
    assert panel.open_button.text() != panel.confirm_button.text()
    assert "存在" in panel.open_button.text()
    assert "解决" in panel.confirm_button.text()
    seen = {}
    panel.resolveRequested.connect(lambda ids, action, note: seen.update(
        resolve=(ids, action, note)))
    panel.open_button.click()
    assert seen["resolve"] == (["a"], "confirmed_open", "")


def test_panel_hides_the_confirm_exists_button_for_plain_advice(panel):
    panel.apply(_view(_item(core_finding=True, requires_human_confirmation=False,
                            severity="informational", filter_group="reference")))
    assert not panel.open_button.isVisibleTo(panel)


def test_panel_hides_decisions_for_advice_that_needs_no_decision(panel):
    panel.apply(_view(_item(core_finding=True, requires_human_confirmation=False,
                            severity="informational", filter_group="reference")))
    assert not panel.confirm_button.isVisibleTo(panel)
    assert panel.edit_button.isVisibleTo(panel), "仍可修改译文"


def test_panel_offers_apply_when_there_is_a_suggestion(panel):
    panel.apply(_view(_item(suggested_target="更好的译文")))
    assert panel.apply_button.isVisibleTo(panel)
    assert panel.apply_button.isEnabled()


def test_panel_source_items_need_a_checkbox_and_a_basis(panel):
    panel.apply(_view(_item(finding_type="source_quality_gate")))
    assert panel.confirm_source_button.isVisibleTo(panel)
    assert not panel.confirm_button.isVisibleTo(panel)
    assert not panel.confirm_source_button.isEnabled()
    panel.source_confirm_box.setChecked(True)
    assert not panel.confirm_source_button.isEnabled(), "没写依据不能点"
    panel.source_note_edit.setText("原页正文清晰可读")
    assert panel.confirm_source_button.isEnabled()


def test_panel_emits_the_signals_the_window_listens_to(panel):
    panel.apply(_view(_item(suggested_target="新译文")))
    seen = {}
    panel.resolveRequested.connect(lambda ids, action, note: seen.update(
        resolve=(ids, action, note)))
    panel.applySuggestionRequested.connect(lambda item, note: seen.update(
        apply=(item["finding_id"], note)))
    panel.editRequested.connect(lambda index: seen.update(edit=index))
    panel.note_edit.setText("依据")
    panel.confirm_button.click()
    panel.preserve_button.click()
    panel.apply_button.click()
    panel.edit_button.click()
    assert seen["resolve"] == (["a"], "preserved", "依据")   # 后一次点击覆盖
    assert seen["apply"] == ("a", "依据")
    assert seen["edit"] == 0


def test_panel_review_task_items_offer_a_rereview(panel):
    panel.apply(_view(_item(kind="stale", finding_id="", decidable=False,
                            filter_group="rereview", title="第 1 段 · 需要重新审校")))
    assert panel.review_button.isVisibleTo(panel)
    assert not panel.confirm_button.isVisibleTo(panel)
    seen = []
    panel.reviewRequested.connect(seen.append)
    panel.review_button.click()
    assert seen == [[0]]


def test_panel_shows_skipped_coverage_as_reviewable_not_completed(panel):
    label = "1 段未执行本轮独立语义审校（按策略跳过）"
    panel.apply({
        "queue_items": [_item(
            id="skipped:segment:0", kind="skipped", filter_group="skipped",
            finding_id="", decidable=False, severity="informational",
            severity_label="未执行独立审校", title="第 1 段 · 未执行独立审校")],
        "filter_counts": {"all": 1, "skipped": 1},
        "readiness": {
            "status": "current", "ready": True,
            "coverage_complete": False, "coverage_status": "skipped",
            "skipped_count": 1, "label": label,
            "detail": "按策略跳过：无确定性风险信号 1 段。",
        },
    })

    assert panel.headline.text() == label
    assert len(panel._visible) == 1
    assert panel.review_button.isVisibleTo(panel)
    assert not panel.confirm_button.isVisibleTo(panel)
    assert "跳过不等于审校通过" in panel.hint.text()


def test_panel_counts_policy_skipped_items_as_reference_not_must(panel):
    from folith.workbench_view import review_workbench_view
    from folith.translation_core import fingerprint

    def event(index):
        return {
            "phase": "formal_review", "review_scope": "current_translation",
            "review_event_id": f"skip-{index}", "segment_ids": [index],
            "decision": "skipped_low_risk", "skip_reason": "clean_deterministic",
            "freshness_status": "current", "stale_segment_ids": [],
            "completion_receipt": {"status": "skipped_low_risk",
                                   "reviewed_segment_ids": []},
            "translation_core": {"final_consumed_input_fingerprint": fingerprint(
                {"segment": index, "version": "v1"})},
        }

    state = {
        "translation_core_review_required": True, "p2_done": True,
        "pairs": [{"source": f"Source {index}", "target": f"译文 {index}"}
                  for index in range(3)],
        "findings": [], "human_actions": [],
        "review_evidence": [event(index) for index in range(3)],
    }
    panel.apply(review_workbench_view(state))
    assert panel.nav["must"].count() == 0
    assert panel.nav["reference"].count() == 3
    assert all(panel._group_of(item) == "reference" for item in panel._items)


def test_opening_an_empty_group_shows_a_hint_and_coming_back_restores_it(panel):
    panel.apply(_view(_item()))
    group = panel._group_of(panel._items[0])
    assert len(panel._visible) == 1
    panel.show_group("reference" if group != "reference" else "must")
    assert panel._visible == []
    assert panel.empty_label.isVisibleTo(panel)
    panel.show_group(group)
    assert len(panel._visible) == 1


# ---- 名字译法不一：审校页与抽屉共用的选项部件 ----------------------------------

def _entity():
    return {"source": "Lycidas", "preferred_target": "利西达斯",
            "observed_targets": ["Lycidas", "利西达斯"],
            "occurrences": [
                {"index": 173, "variants": ["利西达斯"]},
                {"index": 792, "variants": ["Lycidas"]},
                {"index": 795, "variants": ["Lycidas"]}]}


def _entity_view():
    view = _view(_item(id="finding:e", finding_id="e", finding_type="entity_conflict",
                       entity_source="Lycidas", severity="actionable",
                       severity_label="建议处理", filter_group="suggested",
                       segment_index=173, title="第 174 段 · Lycidas"))
    view["entities"] = [_entity()]
    return view


def test_review_page_shows_the_shared_widget_instead_of_the_segment_actions(panel):
    panel.apply(_entity_view())
    assert panel.conflict.isVisibleTo(panel)
    for button in (panel.confirm_button, panel.preserve_button, panel.edit_button,
                   panel.retranslate_button, panel.apply_button):
        assert not button.isVisibleTo(panel)
    options = panel.conflict.options()
    assert [(o["kind"], o["target"]) for o in options] == [
        ("variant", "Lycidas"), ("variant", "利西达斯"), ("custom", ""), ("keep", "")]
    assert panel.conflict.selected_option()["target"] == "利西达斯", "默认选当前定名"


def test_review_page_confirm_paths_use_the_existing_signals(panel):
    panel.apply(_entity_view())
    seen = {"preview": [], "repair": [], "accept": []}
    panel.entityPreviewRequested.connect(lambda s, t: seen["preview"].append((s, t)))
    panel.entityRepairRequested.connect(lambda s, t, p: seen["repair"].append((s, t, p)))
    panel.entityAcceptRequested.connect(seen["accept"].append)
    panel.conflict.select("variant", "Lycidas")
    assert seen["preview"][-1] == ("Lycidas", "Lycidas")
    change = [{"index": 173, "source": "s", "before": "利西达斯", "after": "Lycidas"}]
    panel.conflict.set_preview(change, "Lycidas", "Lycidas")
    panel.conflict.confirm_button.click()
    assert seen["repair"] == [("Lycidas", "Lycidas", change)]
    panel.conflict.select("keep")
    panel.conflict.confirm_button.click()
    assert seen["accept"] == ["Lycidas"]


def test_review_page_segment_links_jump_to_the_segment(panel):
    panel.apply(_entity_view())
    seen = []
    panel.editRequested.connect(seen.append)
    panel.conflict._link("seg:792")
    assert seen == [792]


def test_review_item_without_a_known_entity_keeps_the_segment_actions(panel):
    view = _entity_view()
    view["entities"] = []
    panel.apply(view)
    assert not panel.conflict.isVisibleTo(panel)
    assert panel.edit_button.isVisibleTo(panel)


def test_review_queue_carries_the_entities_for_conflict_findings(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("names.docx")
    state.update(
        p1_done=True, p2_done=True, paras=["Lydia a.", "Lydia b."],
        pairs=[{"source": "Lydia a.", "target": "莉迪亚来了。"},
               {"source": "Lydia b.", "target": "莉迪娅来了。"}])
    registry = core._entity_registry.EntityRegistry()
    registry.observe("Lydia", "莉迪亚", segment_id=0, entity_type="person")
    registry.observe("Lydia", "莉迪娅", segment_id=1, entity_type="person")
    state["entity_registry"] = registry.to_list()
    state["findings"] = [{"type": "entity_conflict", "severity": "actionable",
                          "source": "Lydia", "segment_index": 0, "segment_id": 0,
                          "reason": "实体「Lydia」的当前译名需要确认"}]
    core.save_job_state("entityreview0000001", state)
    view = adapter.review_queue("entityreview0000001")
    items = [item for item in view["queue_items"] if item.get("entity_source")]
    assert [item["entity_source"] for item in items] == ["Lydia"]
    assert [entity["source"] for entity in view["entities"]] == ["Lydia"]


# ---- 默认只列需要决定的项；名字译法不一一个名字一行 ------------------------------

def _mixed_view():
    view = _view(
        _item(id="finding:p", finding_id="p", title="第 1 段 · p"),
        _item(id="finding:s", finding_id="s", filter_group="suggested",
              severity="actionable", title="第 2 段 · s", segment_index=1),
        _item(id="finding:r", finding_id="r", filter_group="reference",
              severity="informational", title="第 3 段 · r", segment_index=2),
        _item(id="stale:segment:4", kind="stale", filter_group="rereview",
              title="第 5 段 · 需要重新审校", segment_index=4),
        _item(id="finding:e", finding_id="e", finding_type="entity_conflict",
              entity_source="Lycidas", filter_group="suggested", severity="actionable",
              segment_index=173, segment_number=174, segment_indexes=[173, 792], title="第 174 段 · Lycidas"))
    view["filter_counts"] = {"all": 5, "pending": 1, "rereview": 1, "suggested": 2,
                             "reference": 1, "skipped": 0}
    view["entities"] = [_entity()]
    return view


def _visible_ids(panel):
    return [item["id"] for item in panel._visible]


def test_default_view_lists_only_items_that_need_a_decision(panel):
    panel.apply(_mixed_view())
    # 左栏四行各是一组，清单只列打开的那一组；默认打开「必须处理」。
    # 没开自动处理时不出现那一行。
    assert [key for key, row in panel.nav.items() if row.isChecked()] == ["must"]
    assert panel.nav["auto"].isHidden()
    assert set(_visible_ids(panel)) == {"finding:p", "stale:segment:4"}
    assert "finding:r" not in _visible_ids(panel), "仅供参考在自己那一行里"
    assert "finding:s" not in _visible_ids(panel), "建议在自己那一行里"


def test_tab_counts_for_the_existing_filters_are_unchanged(panel):
    panel.apply(_mixed_view())
    counts = panel._view["filter_counts"]
    assert counts["all"] == 5 and counts["reference"] == 1 and counts["suggested"] == 2


def test_every_item_is_reachable_through_exactly_one_group(panel):
    panel.apply(_mixed_view())
    seen = []
    for key in ("must", "suggested", "reference"):
        panel.nav[key].click()
        seen += _visible_ids(panel)
    assert sorted(seen) == ["finding:e", "finding:p", "finding:r", "finding:s",
                            "stale:segment:4"]


def test_the_first_non_empty_group_opens_when_nothing_must_be_handled(panel):
    view = _view(_item(id="finding:r", finding_id="r", filter_group="reference",
                       severity="informational"))
    view["filter_counts"] = {"all": 1, "reference": 1}
    panel.apply(view)
    assert _visible_ids(panel) == ["finding:r"]


def test_a_users_group_choice_survives_a_refresh(panel):
    panel.apply(_mixed_view())
    panel.nav["reference"].click()
    panel.apply(_mixed_view())
    assert panel.nav["reference"].isChecked()
    assert _visible_ids(panel) == ["finding:r"]


def test_jumping_to_a_hidden_item_opens_its_group(panel):
    panel.apply(_mixed_view())
    assert panel.select_item_id("finding:r")
    assert panel.nav["reference"].isChecked()
    assert panel.selected_item()["id"] == "finding:r"


def test_entity_rows_are_titled_by_name(panel):
    panel.apply(_mixed_view())
    panel.select_item_id("finding:e")
    assert panel.item_title.text() == "译名不一致：Lycidas"
    # 影响几段写在标题下面那一行，列表行里也看得到。
    assert "影响 2 段" in panel.item_meta.text()
    assert "等 2 段" in panel.list.currentItem().text()


def test_review_queue_has_one_row_per_conflicting_name(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("names.docx")
    state.update(
        p1_done=True, p2_done=True, paras=["Lydia a.", "Lydia b.", "Lydia c."],
        pairs=[{"source": "Lydia a.", "target": "莉迪亚来了。"},
               {"source": "Lydia b.", "target": "莉迪娅来了。"},
               {"source": "Lydia c.", "target": "莉迪娅走了。"}])
    registry = core._entity_registry.EntityRegistry()
    registry.observe("Lydia", "莉迪亚", segment_id=0, entity_type="person")
    registry.observe("Lydia", "莉迪娅", segment_id=1, entity_type="person")
    state["entity_registry"] = registry.to_list()
    state["findings"] = [
        {"type": "entity_conflict", "severity": "actionable", "source": "Lydia",
         "segment_index": index, "segment_id": index, "reason": f"实体「Lydia」第 {index} 处"}
        for index in (0, 1, 2)]
    core.save_job_state("entitygroup00000001", state)
    view = adapter.review_queue("entitygroup00000001")
    rows = [item for item in view["queue_items"] if item.get("entity_source")]
    assert len(rows) == 1 and rows[0]["segment_indexes"] == [0, 1, 2]
    assert view["filter_counts"]["all"] == len(view["queue_items"])
    assert view["filter_counts"]["suggested"] == 1


# ---- 决策时看得见原文：审校详情里内嵌的原页 --------------------------------------

def _with_pdf(panel, monkeypatch, job_id="jobwithpdf00001", state=None):
    """挂上"这个任务有原页"，并把真正的取页/渲染挡在测试外面。"""
    seen = {"load": [], "locate": []}
    monkeypatch.setattr(panel.pdf, "load", lambda value: seen["load"].append(value))
    monkeypatch.setattr(panel.pdf, "locate",
                        lambda index, state=None: seen["locate"].append((index, state)))
    panel.set_pdf_job(job_id, state=state)
    return seen


def test_no_original_page_column_without_a_pdf_source(panel):
    panel.apply(_view(_item(segment_index=3)))
    assert not panel.pdf.isVisibleTo(panel)
    assert not panel.source_button.isVisibleTo(panel)


def test_selecting_an_item_locates_it_in_the_original_page(panel, monkeypatch):
    seen = _with_pdf(panel, monkeypatch)
    panel.apply(_view(_item(segment_index=7)))
    assert seen["load"] == ["jobwithpdf00001"]
    assert panel.pdf.isVisibleTo(panel), "有原页的任务：决定时原文就在旁边"
    assert panel.source_button.isVisibleTo(panel)
    assert seen["locate"][-1][0] == 7


def test_the_page_is_not_relocated_while_the_segment_is_unchanged(panel, monkeypatch):
    """同一段反复刷新（状态变化会重画整个面板）不该反复渲染同一页。"""
    seen = _with_pdf(panel, monkeypatch)
    panel.apply(_view(_item(segment_index=7)))
    panel.apply(_view(_item(segment_index=7)))
    assert [index for index, _ in seen["locate"]] == [7]
    panel.apply(_view(_item(segment_index=9)))
    assert [index for index, _ in seen["locate"]] == [7, 9]


def test_closing_the_original_page_hides_it_and_the_button_brings_it_back(panel, monkeypatch):
    seen = _with_pdf(panel, monkeypatch)
    panel.apply(_view(_item(segment_index=7)))
    panel._close_source()
    assert not panel.pdf.isVisibleTo(panel)
    assert panel.source_button.isVisibleTo(panel), "关掉之后还能再打开"
    panel.source_button.click()
    assert panel.pdf.isVisibleTo(panel)
    assert [index for index, _ in seen["locate"]] == [7, 7], "重新打开要重新定位"


def test_the_locator_gets_the_task_state_instead_of_rereading_it(panel, monkeypatch):
    state = {"pairs": [{"source": "Hello", "target": "你好"}]}
    seen = _with_pdf(panel, monkeypatch, state=state)
    panel.apply(_view(_item(segment_index=0)))
    assert seen["locate"][-1][1] == state


def test_entity_conflicts_locate_the_first_occurrence(panel, monkeypatch):
    """译名项是一个名字一行：原页翻到它第一次出现的那一段。"""
    seen = _with_pdf(panel, monkeypatch)
    panel.apply(_view(_item(id="finding:e", finding_id="e", entity_source="Lycidas",
                            segment_index=None, segment_indexes=[792, 795])))
    assert seen["locate"][-1][0] == 792


def test_segment_links_locate_in_the_original_page_not_the_grid(panel, monkeypatch):
    seen = _with_pdf(panel, monkeypatch)
    panel.apply(_entity_view())
    jumped = []
    panel.editRequested.connect(jumped.append)
    panel.conflict._link("seg:795")
    assert seen["locate"][-1][0] == 795
    assert jumped == [], "有原页时点段号是在原页里翻到它，不是跳去翻译页"


# ---- #102：术语卡详情 ----------------------------------------------------------

def test_term_card_detail_lists_the_paragraphs_that_still_use_the_old_term(panel):
    item = _item(id="finding:t", finding_id="t", finding_type="glossary_stale",
                 severity="actionable", segment_index=0)
    item.update({
        "term_card": True,
        "term_source": "Lycidas",
        "term_target": "利西达斯",
        "term_previous_target": "吕西达斯",
        "term_segment_total": 2,
        "term_segments": [
            {"index": 0, "number": 1, "source": "Lycidas 在诗中",
             "target": "利西达斯在诗中", "uses_frozen": True},
            {"index": 1, "number": 2, "source": "Lycidas 再次出现",
             "target": "吕西达斯再次出现", "uses_frozen": False},
        ],
    })
    panel.apply(_view(item))
    assert panel.select_item_id("finding:t")
    body = panel.item_body.toPlainText()
    assert "Lycidas" in body and "利西达斯" in body
    assert "吕西达斯" in body, "旧译法也要摆出来，用户才知道差在哪"
    assert "未用锁定译法" in body
    # 标题按术语写，不写某一段的段号。
    assert panel.item_title.text().startswith("Lycidas → 利西达斯")


def test_term_card_says_how_many_paragraphs_are_affected(panel):
    item = _item(id="finding:t2", finding_id="t2", finding_type="glossary")
    item.update({"term_card": True, "term_source": "Lycidas",
                 "term_target": "利西达斯", "term_segment_total": 7,
                 "term_segments": []})
    panel.apply(_view(item))
    assert "影响 7 段" in panel.item_meta.text()


# ---- #277：概念决策类术语卡的决定参考字段 ---------------------------------------
# 与 #102 过期译法卡同一套字段与渲染：锁定译法 / 旧译法 / 影响段落。

def _concept_card_view(**term_fields):
    item = _item(id="finding:c277", finding_id="c277",
                 finding_type="entity_conflict", severity="actionable",
                 severity_label="建议处理", filter_group="suggested",
                 entity_source="Aaric", segment_index=1,
                 title="第 2 段 · “Aaric”",
                 source="Aaric appears in chapter 2",
                 target="阿瑞克出现在第2章")
    item.update(term_fields)
    view = _view(item)
    view["entities"] = [{"source": "Aaric", "preferred_target": "阿里克",
                         "observed_targets": ["阿瑞克"],
                         "occurrences": [{"index": 1, "variants": ["阿瑞克"]}]}]
    return view


def test_concept_card_shows_frozen_previous_and_affected_segments(panel):
    view = _concept_card_view(term_frozen_target="阿里克",
                              term_previous_target="阿瑞克",
                              term_segment_total=5,
                              segment_indexes=[1, 2, 3, 4, 5])
    panel.apply(view)
    assert panel.select_item_id("finding:c277")
    body = _detail_text(panel)
    assert "锁定译法" in body and "阿里克" in body
    assert "旧译法" in body and "阿瑞克" in body
    assert "影响段落" in body and "5 段" in body
    # 原有信息不丢：原文 / 当前译文对照与统一译名的操作部件都还在。
    assert "原文" in body and "当前译文" in body
    assert panel.conflict.isVisibleTo(panel)


def test_concept_card_without_frozen_translation_shows_no_empty_field(panel):
    view = _concept_card_view(term_frozen_target="", term_previous_target="",
                              term_segment_total=6,
                              segment_indexes=[0, 1, 2, 3, 4, 5])
    panel.apply(view)
    assert panel.select_item_id("finding:c277")
    body = _detail_text(panel)
    assert "锁定译法" not in body, "没有锁定译法就不显示空字段冒充有值"
    assert "旧译法" not in body
    assert "影响段落" in body and "6 段" in body


def test_concept_card_previous_equal_to_frozen_is_not_repeated(panel):
    view = _concept_card_view(term_frozen_target="阿里克",
                              term_previous_target="阿里克",
                              term_segment_total=3,
                              segment_indexes=[1, 2, 3])
    panel.apply(view)
    assert panel.select_item_id("finding:c277")
    body = _detail_text(panel)
    assert "锁定译法" in body
    assert "旧译法" not in body, "旧译法与锁定译法一致时不重复占一行"


def test_entity_rows_for_the_same_name_merge_the_hit_segments():
    """同名的多条发现项并成一行时，命中段与段数按并后的实际命中重算。"""
    view = _view(
        _item(id="finding:m1", finding_id="m1", finding_type="entity_conflict",
              entity_source="Aaric", segment_index=1,
              term_frozen_target="阿里克", term_previous_target="阿瑞克",
              term_segment_total=3, segment_indexes=[1, 2, 3]),
        _item(id="finding:m2", finding_id="m2", finding_type="entity_conflict",
              entity_source="Aaric", segment_index=9,
              term_segment_total=1),
    )
    adapter._group_entity_conflicts(view)
    merged = next(item for item in view["queue_items"]
                  if item.get("entity_source") == "Aaric")
    assert merged["segment_indexes"] == [1, 2, 3, 9]
    assert merged["term_segment_total"] == 4
    assert merged["term_frozen_target"] == "阿里克"
    assert merged["term_previous_target"] == "阿瑞克"


def _detail_text(panel):
    """Decision workspace v2 splits the inspector: workspace problem/source/target
    live in item_body, the evidence (terminology, recorded decision, group) in
    evidence_body. A detail assertion should read both."""
    return panel.item_body.toPlainText() + "\n" + panel.evidence_body.toPlainText()


# ---- 发现项文案的界面语言（issue 5a） -------------------------------------------
# 交付完整性 / 确定性检查的固定文案由核心拼好（中文），发现项的摘要与建议又是
# 模型可以自由书写的位置：渲染层只走 i18n.tr_dynamic（目录精确匹配），命中的
# 翻成界面语言，命中不了的原样返回——模型文案一个字都不能被改写。

_I18N_LANGUAGES = ("en", "es", "ru", "ar", "fr", "de")


def _has_cjk(text):
    return any("\u4e00" <= char <= "\u9fff" for char in str(text or ""))


@pytest.fixture()
def ui_language():
    from folith.qt import i18n

    previous = i18n.language()

    def switch(code):
        i18n.set_language(code)
        return code

    yield switch
    i18n.set_language(previous)


def _delivery_item(**overrides):
    """交付完整性发现项（Translation Target Invariant）在队列里的真实形状。"""
    summary = "译文仍是 JSON/Markdown transport wrapper，不能作为普通正文交付"
    item = _item(
        severity="blocking", severity_label="必须处理",
        segment_index=14, segment_number=15, identity_detail="格式完整性",
        category="format_integrity", category_label="格式完整性",
        title="第 15 段 · 格式完整性", summary=summary,
        reason=summary, explanation=summary,
        recommendation="重新解析或重新翻译该段；不要把模型原始 transport 响应写入交付产物。",
    )
    item.update(overrides)
    return item


def _queue_texts(panel):
    from PySide6.QtCore import Qt

    texts = []
    for row in range(panel.list.count()):
        entry = panel.list.item(row)
        if entry.data(Qt.ItemDataRole.UserRole):
            texts.append(entry.text())
    return texts


def test_finding_copy_follows_the_ui_language(panel, qtbot_free_app, ui_language):
    """六种语言里，队列标题与详情的标题/问题/建议都不能露出中文。"""
    from folith.qt import i18n

    for code in _I18N_LANGUAGES:
        ui_language(code)
        panel.apply(_view(_delivery_item()))
        queue = _queue_texts(panel)
        title = panel.item_title.text()
        # 段号写在标题下面那一行，问题本身就是标题。
        body = panel.item_meta.text() + "\n" + panel.item_body.toPlainText()
        assert queue, f"{code}: 队列里没有渲染出发现项"
        for text, where in ((queue[0], "queue"), (title, "title"), (body, "body")):
            assert not _has_cjk(text), f"{code}: {where} 仍是中文：{text!r}"
        assert i18n.tr("第 {v0} 段", v0=15) in body
        assert i18n.tr_dynamic(_delivery_item()["summary"]) in title + body
        assert i18n.tr_dynamic(_delivery_item()["recommendation"]) in body
        assert "必须处理" not in panel.item_meta.text()


def test_category_label_in_the_queue_title_is_translated(panel, qtbot_free_app,
                                                        ui_language):
    """没有命中片段的发现项用类别标签当定位说明（_identity_detail）——也要翻译。"""
    for code in _I18N_LANGUAGES:
        ui_language(code)
        panel.apply(_view(_delivery_item(identity_detail="格式完整性",
                                         title="第 15 段 · 格式完整性")))
        assert _has_cjk(panel.item_title.text()) is False, code
        assert _has_cjk(_queue_texts(panel)[0]) is False, code


def test_model_written_copy_is_never_rewritten(panel, qtbot_free_app, ui_language):
    """目录里没有的模型自由文本必须逐字保留（安全边界，不是"顺手翻译"）。"""
    summary = "模型自由文本：这一段读起来别扭"
    recommendation = "模型建议：换个说法，不要动术语"
    for code in _I18N_LANGUAGES:
        ui_language(code)
        panel.apply(_view(_delivery_item(
            summary=summary, reason=summary, explanation=summary,
            recommendation=recommendation)))
        body = panel.item_title.text() + "\n" + panel.item_body.toPlainText()
        assert summary in body, f"{code}: 模型摘要被改写了"
        assert recommendation in body, f"{code}: 模型建议被改写了"
        assert summary in _queue_texts(panel)[0], f"{code}: 队列卡片改写了模型摘要"


def test_punctuation_only_templates_never_match_runtime_text(ui_language):
    from folith import i18n

    ui_language("en")
    for text in ("换个说法，不要动术语", "《海港来信》", "老周（港务局）", "：旧译"):
        assert i18n.tr_dynamic(text) == text


def test_attention_card_copy_follows_the_ui_language(qtbot_free_app, ui_language):
    """工作台右栏「需要注意」的检查项摘要与审校页同一口径。"""
    from folith.qt.segment_assist import AttentionList

    finding = {"severity": "blocking",
               "summary": "译文仍是 JSON/Markdown transport wrapper，不能作为普通正文交付",
               "decidable": False}
    widget = AttentionList()
    for code in _I18N_LANGUAGES:
        ui_language(code)
        widget.set_items([finding], [])
        texts = widget.texts()
        assert texts, f"{code}: 注意卡是空的"
        assert not any(_has_cjk(text) for text in texts), f"{code}: {texts!r}"


# ---------------------------------------------------------------------------
# #1009: signature skip, hidden-page dirty flag, incremental card updates
# ---------------------------------------------------------------------------

def _scale_item(index, **overrides):
    item = {
        "id": f"finding:{index}", "kind": "finding",
        "filter_group": "pending", "priority": 2, "segment_index": index,
        "finding_id": f"f{index}", "core_finding": False,
        "requires_human_confirmation": False, "decidable": True,
        "severity": "blocking", "severity_label": "必须处理",
        "title": f"第 {index + 1} 段 · 问题 {index}",
        "summary": f"摘要 {index}", "suggested_target": "",
        "finding_type": "check",
    }
    item.update(overrides)
    return item


def _scale_view(items, *, groups=None):
    counts = {"must": 0, "suggested": 0, "reference": 0, "auto": 0}
    for item in items:
        group = str(item.get("list_group") or "must")
        if group in counts:
            counts[group] += 1
    return {
        "queue_items": list(items),
        "filter_counts": {"all": len(items), "pending": len(items)},
        "readiness": {"label": "待审校", "detail": "有未处理项"},
        "finding_groups": list(groups or []),
        "group_counts": counts,
        "qa_triage_enabled": False,
    }


def _list_snapshot(panel):
    from PySide6.QtCore import Qt
    rows = []
    for row in range(panel.list.count()):
        entry = panel.list.item(row)
        rows.append((
            entry.text(), entry.toolTip(),
            entry.data(Qt.ItemDataRole.UserRole),
            entry.data(Qt.ItemDataRole.UserRole + 1),
            entry.data(Qt.ItemDataRole.AccessibleTextRole),
        ))
    return rows


def test_review_panel_skips_list_rebuild_when_view_signature_unchanged(panel):
    import copy
    second = _scale_item(1, list_group="suggested")
    view = _scale_view([_scale_item(0), _scale_item(2), second])
    panel.apply(view)
    panel.nav["suggested"].click()
    panel.select_item_id("finding:1")
    assert panel.selected_item().get("id") == "finding:1"
    group = panel._group
    rows_before = _list_snapshot(panel)
    rebuilt = []
    original = panel._rebuild_list

    def counting_rebuild():
        rebuilt.append(True)
        original()

    panel._rebuild_list = counting_rebuild
    panel.apply(copy.deepcopy(view))
    assert rebuilt == []
    assert _list_snapshot(panel) == rows_before
    assert panel.selected_item().get("id") == "finding:1"
    assert panel._group == group


def test_review_panel_incremental_update_matches_full_rebuild(panel):
    import copy
    import random
    from folith.qt.review_panel import ReviewPanel
    rng = random.Random(1009)
    items = [_scale_item(index) for index in range(24)]
    view = _scale_view(items)
    panel.apply(view)
    reference = ReviewPanel()
    reference.apply(copy.deepcopy(view))
    for step in range(18):
        changed = copy.deepcopy(view)
        queue = changed["queue_items"]
        action = rng.choice(["summary", "title", "severity", "move", "add",
                             "remove", "group", "order"])
        if action == "summary" and queue:
            queue[rng.randrange(len(queue))]["summary"] = f"新摘要 {step}"
        elif action == "title" and queue:
            queue[rng.randrange(len(queue))]["title"] = f"新标题 {step}"
        elif action == "severity" and queue:
            queue[rng.randrange(len(queue))]["severity_label"] = f"等级 {step}"
        elif action == "move" and len(queue) > 1:
            item = queue.pop(rng.randrange(len(queue)))
            queue.insert(rng.randrange(len(queue) + 1), item)
        elif action == "add":
            queue.append(_scale_item(1000 + step, priority=6,
                                     list_group=rng.choice(["must", "suggested"])))
        elif action == "remove" and queue:
            queue.pop(rng.randrange(len(queue)))
        elif action == "group" and queue:
            item = queue[rng.randrange(len(queue))]
            item["list_group"] = rng.choice(["must", "suggested", "reference"])
        elif action == "order" and len(queue) > 1:
            rng.shuffle(queue)
        changed["group_counts"] = {
            name: sum((item.get("list_group") or "must") == name for item in queue)
            for name in ("must", "suggested", "reference", "auto")
        }
        panel.apply(changed)
        reference = ReviewPanel()
        reference.apply(copy.deepcopy(changed))
        assert _list_snapshot(panel) == _list_snapshot(reference), (
            step, action)
        assert [item.get("id") for item in panel._visible] == \
            [item.get("id") for item in reference._visible], (step, action)
        assert panel._selected_id == reference._selected_id, (step, action)
        assert panel._group == reference._group, (step, action)
        view = changed


def test_review_panel_changed_view_only_changes_that_row(panel):
    import copy
    view = _scale_view([_scale_item(index) for index in range(12)])
    panel.apply(view)
    before = [panel.list.item(index).text() for index in range(panel.list.count())]
    moved = []
    for signal in (panel.list.model().rowsInserted, panel.list.model().rowsRemoved,
                   panel.list.model().modelReset):
        signal.connect(lambda *args: moved.append(args))
    changed = copy.deepcopy(view)
    changed["queue_items"][4]["summary"] = "只改这一条"
    panel.apply(changed)
    after = [panel.list.item(index) for index in range(panel.list.count())]
    assert len(before) == len(after)
    changed_rows = [
        position for position, (old_text, new_text)
        in enumerate(zip(before, [entry.text() for entry in after]))
        if old_text != new_text]
    # Only the text for finding:4 changes; no row is inserted, removed or rebuilt.
    assert moved == []
    assert len(changed_rows) == 1, changed_rows
    row = changed_rows[0]
    assert "finding:4" in str(after[row].data(256))
    assert "只改这一条" in after[row].text()


def test_review_panel_defers_hidden_build_and_flushes_on_return(qtbot_free_app):
    from PySide6.QtWidgets import QTabWidget, QWidget
    from folith.qt.review_panel import ReviewPanel
    tabs = QTabWidget()
    other = QWidget()
    panel = ReviewPanel()
    tabs.addTab(other, "other")
    tabs.addTab(panel, "review")
    tabs.setCurrentIndex(0)
    first = _scale_view([_scale_item(0), _scale_item(1)])
    panel.apply(first)
    assert panel.list.count() == 0
    assert panel._list_dirty is True
    tabs.setCurrentWidget(panel)
    assert panel.list.count() > 0
    assert panel._list_dirty is False
    panel.select_item_id("finding:0")
    group = panel._group
    # Hide again, apply a changed view: list stays stale, only dirty is set.
    tabs.setCurrentWidget(other)
    second = _scale_view([_scale_item(0, summary="隐藏期间变化"),
                          _scale_item(1), _scale_item(2)])
    panel.apply(second)
    assert panel._list_dirty is True
    assert "隐藏期间变化" not in "".join(
        panel.list.item(i).text() for i in range(panel.list.count()))
    tabs.setCurrentWidget(panel)
    assert panel._list_dirty is False
    assert panel.selected_item().get("id") == "finding:0"
    assert panel._group == group
    assert "隐藏期间变化" in "".join(
        panel.list.item(i).text() for i in range(panel.list.count()))
    tabs.deleteLater()


def test_review_panel_large_projection_stays_under_one_second(qtbot_free_app):
    import copy
    import time
    from folith.qt.review_panel import ReviewPanel
    items = [_scale_item(index) for index in range(6260)]
    view = _scale_view(items)
    panel = ReviewPanel()
    panel.apply(view)
    assert panel.list.count() == 6260
    props = []
    for step in range(10):
        projection = copy.deepcopy(view)
        if step % 2:
            projection["queue_items"][step]["summary"] = f"刷新 {step}"
        started = time.perf_counter()
        panel.apply(projection)
        props.append(time.perf_counter() - started)
        if step % 2:
            view = projection
    assert max(props) < 1.0, props
    assert panel.list.count() == 6260


def test_review_panel_theme_switch_refreshes_detail_with_current_theme(
        panel, qtbot_free_app):
    import copy
    from folith.qt import i18n
    from folith.qt import style
    from folith.qt.review_panel import ReviewPanel

    app = qtbot_free_app
    previous_language = i18n.language()
    try:
        i18n.set_language("zh-CN")
        style.apply_theme(app, "light")
        view = _view(_delivery_item())
        panel.apply(view)
        light_html = panel.item_body.toHtml()
        style.apply_theme(app, "dark")
        panel.apply(copy.deepcopy(view))
        dark_html = panel.item_body.toHtml()
        fresh = ReviewPanel()
        fresh.apply(copy.deepcopy(view))
        assert dark_html == fresh.item_body.toHtml()
        assert dark_html != light_html
    finally:
        style.apply_theme(app, "light")
        i18n.set_language(previous_language)


def test_review_panel_busy_updates_action_buttons_on_same_view(panel):
    import copy
    view = _view(_item())
    panel.apply(copy.deepcopy(view), busy=False)
    assert panel.confirm_button.isEnabled()
    assert panel.open_button.isEnabled()
    panel.apply(copy.deepcopy(view), busy=True)
    assert not panel.confirm_button.isEnabled()
    assert not panel.open_button.isEnabled()
    assert not panel.preserve_button.isEnabled()
    assert not panel.edit_button.isEnabled()
    panel.apply(copy.deepcopy(view), busy=False)
    assert panel.confirm_button.isEnabled()
    assert panel.open_button.isEnabled()
    assert panel.preserve_button.isEnabled()
    assert panel.edit_button.isEnabled()


def test_review_panel_language_switch_does_not_recompute_card_payload_twice(
        panel, qtbot_free_app):
    import copy
    from folith.qt import i18n

    previous_language = i18n.language()
    try:
        i18n.set_language("zh-CN")
        items = [_scale_item(index) for index in range(40)]
        view = _scale_view(items)
        panel.apply(view)
        calls = []
        original = panel._card_payload

        def counting(item):
            calls.append(item.get("id"))
            return original(item)

        panel._card_payload = counting
        i18n.set_language("fr")
        panel.apply(copy.deepcopy(view))
        assert len(calls) <= len(items), calls
        assert _list_snapshot(panel) == _list_snapshot(_fresh_french_panel(view))
    finally:
        i18n.set_language(previous_language)


def _fresh_french_panel(view):
    from folith.qt.review_panel import ReviewPanel
    fresh = ReviewPanel()
    fresh.apply(view)
    return fresh
