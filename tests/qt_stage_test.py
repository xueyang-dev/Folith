"""工作台的阶段模型与步骤条：准备 → 翻译 → 审校 → 交付。

钉住的是"现在走到哪一步、下一步做什么"这一个口径：

* 头部不再用三个互相对不上的芯片，而是由 `stage.stage_view` 一处算出每一步的状态；
* 审校一步的数字来自 `folith.workbench_view` 的同一份投影（与交付门禁同一规则）；
* 任务没开始时只有「准备」可去，后面三步是锁住的。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from folith.qt import stage  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402


@pytest.fixture(autouse=True)
def chinese():
    from folith.qt import i18n

    i18n.set_language("zh-CN")
    yield


def _review(**progress) -> dict:
    """最小的审校投影：只放 stage_view 会读的字段。"""
    base = {"failed": 0, "stale": 0, "missing": 0, "blocking": 0, "skipped": 0}
    base.update(progress)
    ready = not any(base[key] for key in ("failed", "stale", "missing", "blocking"))
    return {"readiness": {"required": True, "ready": ready,
                          "status": "current" if ready else "failed",
                          "skipped_count": base["skipped"]},
            "progress": base,
            "primary_action": {"kind": "delivery", "label": "前往交付"}}


def _steps(view: dict) -> dict:
    return {item["id"]: item for item in view["steps"]}


def test_a_task_that_has_not_started_only_offers_preparation():
    view = stage.stage_view(started=False, runtime={}, state={}, review={}, delivery={})
    steps = _steps(view)
    assert view["current"] == stage.PREPARE
    assert steps["prepare"]["state"] == stage.CURRENT
    assert [steps[s]["state"] for s in ("translate", "review", "deliver")] == [stage.LOCKED] * 3
    assert view["action"] is None


def test_running_translation_shows_the_cores_own_progress_and_unit():
    view = stage.stage_view(
        started=True,
        runtime={"status": "running",
                 "stage_progress": {"completed": 2, "total": 8, "unit": "批次"}},
        state={"paras": ["p"] * 8, "pairs": [{"target": "a"}, {"target": "b"}, {"target": ""}]},
        review={}, delivery={})
    translate = _steps(view)["translate"]
    assert translate["state"] == stage.CURRENT
    # 已译 / 总段数，不是内部的「批次」（acceptance-feedback 第 5 条第 5 点）。
    assert translate["hint"] == "2/8 段"
    assert view["current"] == stage.TRANSLATE
    assert view["action"] is None, "运行中的控制在头部的运行按钮上，不重复推荐动作"


def test_streaming_recognition_is_not_crammed_into_the_step():
    state = {"paras": ["p"] * 8, "pairs": [{"target": "a"}, {"target": "b"}],
             "streaming_ingest": {"status": "running", "pages_done": 40, "pages_total": 308}}
    view = stage.stage_view(
        started=True,
        runtime={"status": "running",
                 "stage_progress": {"completed": 2, "total": 8, "unit": "批次"}},
        state=state, review={}, delivery={})
    assert _steps(view)["translate"]["hint"] == "2/8 段"


def test_unit_progress_beats_batch_progress_and_falls_back_to_the_segment_count():
    both = stage.stage_view(
        started=True,
        runtime={"status": "running", "progress_completed": 3, "progress_total": 10,
                 "stage_progress": {"completed": 1, "total": 4, "unit": "批次"}},
        state={}, review={}, delivery={})
    assert _steps(both)["translate"]["hint"] == "3/10 段"
    bare = stage.stage_view(started=True, runtime={"status": "running"},
                            state={"pairs": [{}, {}]}, review={}, delivery={})
    assert _steps(bare)["translate"]["hint"] == "0/2 段"
    nothing = stage.stage_view(started=True, runtime={"status": "idle"},
                               state={}, review={}, delivery={})
    assert _steps(nothing)["translate"]["hint"] == ""


def test_strict_terms_gate_holds_translation_on_the_terms_step():
    view = stage.stage_view(started=True, runtime={"status": "idle"}, state={"p1_done": True},
                            review={}, delivery={}, terms_blocked=True)
    translate = _steps(view)["translate"]
    assert translate["state"] == stage.ATTENTION and translate["hint"] == "待确认术语"
    assert view["current"] == stage.TRANSLATE


def test_a_failed_run_marks_translation_as_needing_attention():
    view = stage.stage_view(started=True, runtime={"status": "failed"},
                            state={"pairs": []}, review={}, delivery={})
    assert _steps(view)["translate"]["state"] == stage.ATTENTION


def test_failed_review_points_at_review_with_the_segments_to_retry():
    review = _review(failed=22)
    review["primary_action"] = {"kind": "review_segments", "label": "重试失败的 22 段",
                                "segment_ids": [3, 4]}
    view = stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}] * 647}, review=review,
        delivery={"can_deliver": False, "issues": ["审校未完成"]})
    steps = _steps(view)
    assert steps["translate"]["state"] == stage.DONE and steps["translate"]["hint"] == "647 段"
    assert steps["review"]["state"] == stage.ATTENTION
    assert steps["review"]["hint"] == "22 段未完成"
    assert steps["deliver"]["state"] == stage.TODO, "审校没过，交付还轮不到"
    assert view["current"] == stage.REVIEW
    assert view["action"]["kind"] == "review_segments"
    assert view["action"]["segment_ids"] == [3, 4]
    assert view["action"]["label"] == "重试失败的 22 段"


def test_review_hints_cover_stale_blocking_and_missing():
    def hint(**progress):
        view = stage.stage_view(started=True, runtime={"status": "completed"},
                                state={"p2_done": True}, review=_review(**progress),
                                delivery={})
        return _steps(view)["review"]

    assert hint(stale=2)["hint"] == "2 段需重审" and hint(stale=2)["state"] == stage.ATTENTION
    assert hint(blocking=1)["hint"] == "必须处理 1"
    assert hint(missing=5)["hint"] == "5 段待审" and hint(missing=5)["state"] == stage.CURRENT


def test_skipped_segments_are_visible_without_blocking_delivery():
    review = _review(skipped=4)
    review["readiness"].update(coverage_complete=False, coverage_status="partial")
    view = stage.stage_view(started=True, runtime={"status": "completed"},
                            state={"p2_done": True, "pairs": [{}] * 10},
                            review=review,
                            delivery={"can_deliver": True})
    steps = _steps(view)
    assert steps["review"]["state"] == stage.CURRENT
    assert steps["review"]["hint"] == "4 段未送审（只把有风险信号的批次送独立审校）"
    assert steps["deliver"]["state"] == stage.CURRENT
    assert steps["deliver"]["hint"] == "可以交付"


def test_blocking_findings_still_count_when_independent_review_is_off():
    """没启用独立审校的任务，旧的交付门禁仍然看未解决的阻断项。"""
    review = {"readiness": {"required": False, "ready": True, "status": "not_required"},
              "progress": {"blocking": 1},
              "primary_action": {"kind": "handle_finding", "label": "继续处理 1 个必须处理的问题",
                                 "item_id": "f1"}}
    view = stage.stage_view(started=True, runtime={"status": "completed"},
                            state={"p2_done": True}, review=review, delivery={})
    review_step = _steps(view)["review"]
    assert review_step["state"] == stage.ATTENTION and review_step["hint"] == "必须处理 1"
    assert view["action"]["kind"] == "handle_finding" and view["action"]["item_id"] == "f1"
    review["progress"]["blocking"] = 0
    cleared = stage.stage_view(started=True, runtime={"status": "completed"},
                               state={"p2_done": True}, review=review, delivery={})
    assert _steps(cleared)["review"]["state"] == stage.SKIPPED
    assert _steps(cleared)["review"]["hint"] == "未启用"
    # 跳过的审校不打"完成"的勾，但照样放行交付。
    assert _steps(cleared)["deliver"]["state"] == stage.CURRENT


@pytest.mark.parametrize(("label", "expected"), [
    ("继续处理 4 个必须处理的问题", "Resolve required issues (4)"),
    ("检查 2 个建议", "Check 2 suggestions"),
])
def test_review_finding_action_is_localized(label, expected):
    from folith.qt import i18n

    i18n.set_language("en")
    action = stage._action({"primary_action": {"kind": "handle_finding",
                                                "label": label, "item_id": "f1"}},
                           {}, stage.REVIEW)
    assert action["label"] == expected
    assert action["item_id"] == "f1"


def test_review_enabled_task_is_not_described_as_disabled_without_the_flag():
    """A task that saved review=on must not show "未启用" just because the
    derived readiness flag was never written (#1093)."""
    from folith.workbench_view import review_workbench_view

    state = {"p2_done": True, "enable_review": True,
             "pairs": [{"source": "s", "target": "t"}]}
    review = review_workbench_view(state)
    assert review["readiness"]["required"] is True
    view = stage.stage_view(started=True, runtime={"status": "completed"},
                            state=state, review=review, delivery={})
    review_step = _steps(view)["review"]
    assert review_step["state"] != stage.SKIPPED
    assert review_step["hint"] != "未启用"


def test_a_clean_review_hands_over_to_delivery():
    view = stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}]}, review=_review(),
        delivery={"can_deliver": True, "snapshot": {}})
    steps = _steps(view)
    assert steps["review"]["state"] == stage.DONE
    assert steps["deliver"]["state"] == stage.CURRENT and steps["deliver"]["hint"] == "可以交付"
    assert view["current"] == stage.DELIVER
    assert view["action"] == {"kind": "deliver", "label": "生成交付",
                              "short_label": "交付译文", "target": "deliver"}


def test_a_frozen_delivery_finishes_the_line():
    view = stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}]}, review=_review(),
        delivery={"can_deliver": False,
                  "snapshot": {"current": True, "latest": {"snapshot_version": 2}}})
    steps = _steps(view)
    assert steps["deliver"]["state"] == stage.DONE and steps["deliver"]["hint"] == "已交付 v2"
    assert view["action"] is None


def test_other_delivery_blockers_are_flagged_on_the_delivery_step():
    view = stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True}, review=_review(),
        delivery={"can_deliver": False, "issues": ["译文未通过交付完整性检查"]})
    assert _steps(view)["deliver"]["state"] == stage.ATTENTION


def test_missing_inputs_never_raise():
    view = stage.stage_view(started=True, runtime=None, state=None, review=None,
                            delivery=None)
    assert [item["id"] for item in view["steps"]] == list(stage.STEP_IDS)


# ----------------------------------------------------------------- 步骤条 ----

@pytest.fixture()
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _bar(qapp, view):
    from folith.qt.stagebar import StageBar

    bar = StageBar()
    bar.set_stages(view)
    return bar


def test_locked_steps_cannot_be_opened(qapp):
    bar = _bar(qapp, stage.stage_view(started=False, runtime={}, state={}, review={},
                                      delivery={}))
    seen: list[str] = []
    bar.pageRequested.connect(seen.append)
    for step in ("translate", "review", "deliver"):
        assert bar.steps[step].isEnabled() is False
        bar.steps[step].click()
    assert seen == []
    assert bar.steps["prepare"].state() == stage.CURRENT


def test_stage_hint_does_not_impose_its_preferred_width(qapp):
    bar = _bar(qapp, stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}]}, review=_review(failed=1), delivery={}))
    review = bar.steps["review"]

    assert review.hint() == "1 段未完成"
    assert "1 段未完成" in review.accessibleName()
    with_hint = review._size_hint(show_hint=True).width()
    without_hint = review.minimumSizeHint().width()
    assert without_hint < with_hint

    bar.resize(bar.minimumSizeHint().width(), bar.minimumSizeHint().height())
    bar.show()
    qapp.processEvents()
    # B-134：压缩后尺寸与绘制同步——不再画提示，sizeHint 也收紧到无提示的宽度，
    # 控件宽度贴着无提示宽度（而不是继续按「含提示」的宽度占位、右侧留一片空底）。
    assert review.hint_visible_at(review.width()) is False, \
        "空间不够时不该画状态提示"
    assert review.width() <= without_hint + 1, \
        "步骤条压缩后不该继续按含提示的宽度占位（会留下空白胶囊）"
    # 松开窗口后提示重新出现。
    bar.resize(bar.sizeHint().width() + 200, bar.sizeHint().height())
    qapp.processEvents()
    assert review.hint_visible_at(review.width()) is True
    bar.close()


def test_steps_open_their_pages_and_prepare_is_inert_once_done(qapp):
    bar = _bar(qapp, stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}]}, review=_review(failed=1), delivery={}))
    seen: list[str] = []
    bar.pageRequested.connect(seen.append)
    bar.steps["review"].click()
    bar.steps["deliver"].click()
    bar.steps["prepare"].click()
    assert seen == ["review", "deliver"]
    assert bar.steps["prepare"].isEnabled() is False


def test_active_page_lights_the_matching_step_or_more(qapp):
    bar = _bar(qapp, stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}]}, review=_review(), delivery={}))
    bar.set_more_pages([("terms", "术语"), ("report", "报告")],
                       actions=[("followup", "检查与修复"), ("activity", "运行记录")])
    bar.set_active_page("review")
    assert bar.steps["review"].is_active() and not bar.steps["deliver"].is_active()
    assert not bar.more_button.isChecked()
    bar.set_active_page("terms")
    # 正在看「更多」里的一页：按钮亮起并写出这一页的名字。
    assert bar.more_button.isChecked() and not bar.steps["review"].is_active()
    assert bar.more_button.text() == "术语"
    labels = [a.text() for a in bar.more_menu.actions()]
    assert labels == ["术语", "报告", "", "检查与修复", "运行记录"], labels
    checkable = [a.isCheckable() for a in bar.more_menu.actions() if a.text()]
    assert checkable == [True, True, False, False], "面板动作不是页面，不打勾"
    seen = []
    bar.pageRequested.connect(seen.append)
    bar.more_menu.actions()[3].trigger()
    assert seen == ["followup"]


def test_side_entries_hide_before_the_task_starts(qapp):
    bar = _bar(qapp, stage.stage_view(started=False, runtime={}, state={}, review={},
                                      delivery={}))
    bar.set_more_pages([("terms", "术语")], actions=[("followup", "检查与修复")])
    bar.set_side_visible(False)
    assert bar.more_button.isHidden()
    bar.set_side_visible(True)
    assert not bar.more_button.isHidden()
    bar.set_more_pages([])
    assert bar.more_button.isHidden(), "菜单里什么都没有时，更多整个收起"


# --------------------------------------------------- B-134：三处口径一致 ----

def test_qa_phase_moves_the_highlight_to_review_and_uses_the_same_denominator():
    """B-134：已译 100% 且正在检查第 111 批时，三处口径一致。

    构造「已译 100%、检查第 111 批」的状态：翻译一步已完成、审校一步高亮为当前，
    ``stage_headline`` 给出的阶段是「审校 / 译后检查进行中」，百分比用**这一阶段**
    的批次分母（而不是把「已译 100%」和「检查第 N 批」并排摆着）。步骤条、进度卡
    标题、底栏都读同一个 ``stage_headline``，所以口径天然一致。
    """
    state = {"p2_done": True, "pairs": [{"target": "a"}] * 100}
    runtime = {
        "status": "running",
        "operation_id": "translation_qa",
        "stage_progress": {"completed": 111, "total": 111, "unit": "批次"},
    }
    view = stage.stage_view(started=True, runtime=runtime, state=state,
                            review={}, delivery={})
    steps = _steps(view)
    # 步骤条：翻译已完成、审校高亮为当前（不再停在翻译）。
    assert steps["translate"]["state"] == stage.DONE
    assert steps["review"]["state"] == stage.CURRENT
    assert view["current"] == stage.REVIEW
    # 进度卡标题 / 百分比：阶段是「译后检查进行中」，分母是本阶段的批次。
    headline = view["headline"]
    assert headline["stage"] == stage.REVIEW
    assert headline["label_key"] == "译后检查进行中"
    assert headline["percent"] == 100  # 111/111 批次


def test_translation_phase_uses_its_own_batch_denominator():
    state = {"p2_done": False}
    runtime = {"status": "running", "operation_id": "translation_generation",
               "stage_progress": {"completed": 2, "total": 8, "unit": "批次"}}
    view = stage.stage_view(started=True, runtime=runtime, state=state,
                            review={}, delivery={})
    assert _steps(view)["translate"]["state"] == stage.CURRENT
    assert view["headline"]["stage"] == stage.TRANSLATE
    assert view["headline"]["label_key"] == "翻译进行中"
    assert view["headline"]["percent"] == 25  # 2/8 批次


def test_qa_headline_percent_matches_the_card_and_footer_source():
    """三处（步骤条 / 进度卡 / 底栏）都从 ``stage_headline`` 取阶段与百分比。"""
    runtime = {"status": "running", "operation_id": "translation_review",
               "stage_progress": {"completed": 3, "total": 6, "unit": "批次"}}
    headline = stage.stage_headline(runtime=runtime, state={"p2_done": True})
    # 底栏与进度卡用的是同一个 dict；这里断言它与步骤条 current 描述的阶段一致。
    assert headline["stage"] == stage.REVIEW and headline["percent"] == 50
    view = stage.stage_view(started=True, runtime=runtime,
                            state={"p2_done": True, "pairs": [{}]},
                            review={}, delivery={})
    assert view["current"] == stage.REVIEW
    assert view["headline"]["percent"] == headline["percent"]


# --------------------------------------------------- B-134：胶囊贴合文字 ----

def test_narrow_capsule_hugs_the_text_without_a_gutter(qapp):
    """B-134：比带 hint 宽度略窄时，高亮胶囊贴合实际文字，不留大片空白。"""
    bar = _bar(qapp, stage.stage_view(
        started=True, runtime={"status": "completed"},
        state={"p2_done": True, "pairs": [{}]}, review=_review(), delivery={}))
    translate = bar.steps["translate"]
    with_hint = translate._size_hint(show_hint=True).width()
    # 分配一个只比含 hint 宽度小几像素的宽度。
    translate.resize(with_hint - 4, translate.height())
    # 不该画提示（放不下），胶囊宽度应贴合「标签 + 内边距」，远小于控件宽度。
    capsule = translate.content_geometry().highlight.width()
    assert translate.hint_visible_at(translate.width()) is False
    assert capsule <= translate.width() + 1
    assert capsule < with_hint - 4, "窄窗下不该按含 hint 的宽度画出大段空底"


def _painted_columns(button, monkeypatch, scale=4):
    """真的画一遍，量出高亮的左右边和里面内容的左右边（逻辑像素）。"""
    from PySide6.QtGui import QImage

    from folith.qt import stagebar

    # 高亮换成纯绿、勾换成黑：高亮和白底混出来的边缘像素绿色分量都是满的，内容则不是。
    real = stagebar.theme_module.tokens
    monkeypatch.setattr(stagebar.theme_module, "tokens", lambda theme: {
        **real(theme), "library-field": "#00ff00", "library-ink-2": "#000000"})
    image = QImage(button.size() * scale, QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(scale)
    image.fill(0xFFFFFF)
    button.render(image)
    middle = image.height() // 2
    filled = [x for x in range(image.width()) if image.pixelColor(x, middle).red() < 128
              or image.pixelColor(x, middle).green() < 200]
    ink = [x for x in range(image.width())
           if any(image.pixelColor(x, y).green() < 160 for y in range(image.height()))]
    return (filled[0] / scale, (filled[-1] + 1) / scale, ink[0] / scale, (ink[-1] + 1) / scale)


@pytest.mark.parametrize("rtl", [False, True], ids=["ltr", "rtl"])
@pytest.mark.parametrize("state, hint, squeezed", [
    (stage.DONE, "", False), (stage.CURRENT, "", False), (stage.ATTENTION, "", False),
    (stage.SKIPPED, "22 段未完成", False), (stage.ATTENTION, "22 段未完成", False),
    (stage.ATTENTION, "22 段未完成", True), (stage.SKIPPED, "22 段未完成", True),
], ids=["check", "plain", "bang", "plain-hint", "bang-hint", "bang-squeezed", "plain-squeezed"])
def test_highlight_wraps_everything_with_equal_padding(qapp, monkeypatch, state, hint, squeezed, rtl):
    """高亮包住「勾/叹号 + 文字 + 提示」，左右留白相等；提示被挤掉时不留空底。"""
    from PySide6.QtCore import Qt

    from folith.qt.stagebar import StepButton

    button = StepButton(stage.REVIEW, 3)
    set_layout_direction(button, Qt.LayoutDirection.RightToLeft if rtl
                              else Qt.LayoutDirection.LeftToRight)
    button.set_step("翻译", state, hint)
    button.set_active(True)
    button.resize(button._size_hint(show_hint=bool(hint)).width() - (4 if squeezed else 0),
                  button.HEIGHT)
    geometry = button.content_geometry()
    assert (geometry.hint is not None) is (bool(hint) and not squeezed)
    assert (geometry.marker is not None) is (state in (stage.DONE, stage.ATTENTION))

    left, right, first, last = _painted_columns(button, monkeypatch)
    # 字形和图标自带一点边距，所以量出来的留白允许比 PAD 多一点、两侧差一点。
    before, after = first - left, right - last
    assert before >= button.PAD - 1 and after >= button.PAD - 1, (left, first, last, right)
    assert abs(before - after) <= 4, (before, after)
    # 四步一样宽：短标签居中；内容撑满以后留白就是 PAD，不留空底。
    if right - left > button.WIDTH + 1:
        assert max(before, after) <= button.PAD + 3, (before, after)
    # 从阅读方向的起点贴着控件边开始。
    assert (button.width() - right if rtl else left) <= 0.5
    button.deleteLater()


def test_step_check_is_drawn_at_the_screens_pixel_density(qapp, monkeypatch):
    """2 倍屏上勾要按 2 倍像素画：放大的低清图每 2×2 个像素都是同一个颜色。"""
    from PySide6.QtGui import QImage

    from folith.qt.stagebar import StepButton

    monkeypatch.setattr(StepButton, "devicePixelRatioF", lambda _self: 2.0)
    button = StepButton(stage.TRANSLATE, 2)
    button.set_step("翻译", stage.DONE, "")
    button.resize(button.sizeHint())
    image = QImage(button.size() * 2, QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(2)
    image.fill(0xFFFFFF)
    button.render(image)
    marker = button.content_geometry().marker
    x0, y0, side = int(marker.x() * 2), int(marker.y() * 2), button.MARKER * 2
    blocks = [{image.pixel(x + dx, y + dy) for dx in (0, 1) for dy in (0, 1)}
              for x in range(x0, x0 + side, 2) for y in range(y0, y0 + side, 2)]
    assert any(len(block) > 1 for block in blocks), "勾是把低清图放大画出来的"
    button.deleteLater()


def test_directly_drawn_icons_carry_the_pixel_density(qapp, monkeypatch):
    """下拉框箭头、通知条图标与步骤条的勾走同一条路，也不能是低清图。"""
    from PySide6.QtWidgets import QWidget

    from folith.qt import icons, style
    from folith.qt.notifications import NoticeBanner, Toast

    plain, sharp = icons.pixmap("check", 12), icons.pixmap("check", 12, dpr=2.0)
    assert (plain.width(), sharp.width()) == (12, 24)
    assert sharp.deviceIndependentSize().width() == 12

    monkeypatch.setattr(QWidget, "devicePixelRatioF", lambda _self: 2.0, raising=False)
    seen = []
    real = icons.pixmap
    monkeypatch.setattr(icons, "pixmap", lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])
    host = QWidget()
    host.resize(400, 200)
    combo = style.ComboBox(host)
    combo.grab()
    Toast(host).present("已保存")
    NoticeBanner(host).set_notice("已保存")
    assert len(seen) >= 3
    assert all(item.devicePixelRatio() == 2.0 for item in seen)
    host.deleteLater()
