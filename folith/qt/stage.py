"""工作台的阶段模型：一个任务现在走到哪一步、下一步该做什么。

导入之后的主线固定为 **准备 → 翻译 → 审校 → 交付**。以前这条线索散落在头部的
三个芯片、一个运行状态词和十个页签里，四处口径不一（头部说"已完成"，交付页说
"阻断 1 项"，审校页又是另一个数）。这里只做一件事：把已经存在的事实——运行视图、
审校就绪（`folith.workbench_view` 给出的同一份投影）、交付预检——折成
"每一步的状态 + 一个推荐动作"，界面只负责画它。

纯函数、不依赖 Qt：可以直接用字典测。
"""
from __future__ import annotations

from typing import Any, Mapping

from . import i18n, status_text
from folith.application.next_step import next_step

PREPARE, TRANSLATE, REVIEW, DELIVER = "prepare", "translate", "review", "deliver"
STEP_IDS = (PREPARE, TRANSLATE, REVIEW, DELIVER)

#: 步骤标签（中文原文即目录键）。
STEP_LABELS = {PREPARE: "准备", TRANSLATE: "翻译", REVIEW: "审校", DELIVER: "交付"}

#: 步骤条里的短名。980–1440 逻辑 px 的顶栏放不下四段完整长语言标签；
#: 短名在目录里翻译，完整名仍留在 tooltip 与无障碍名称里。
STEP_SHORT_LABELS = {PREPARE: "准备步骤", TRANSLATE: "翻译步骤",
                     REVIEW: "审校步骤", DELIVER: "交付步骤"}

#: 步骤状态。`done` 已完成；`current` 轮到它；`attention` 轮到它且有东西卡住；
#: `todo` 还没轮到；`locked` 暂时不可进入（任务还没开始）；`skipped` 这个任务不走
#: 这一步（没启用独立审校）——放行后面的步骤，但不打"完成"的勾：没做过的事不算做完。
DONE, CURRENT, ATTENTION, TODO, LOCKED, SKIPPED = (
    "done", "current", "attention", "todo", "locked", "skipped")

_RUNNING = frozenset({"running", "pausing", "cancelling", "resume_requested",
                      "starting", "queued", "waiting_external", "waiting_manual"})
_TROUBLED = frozenset({"failed", "stalled", "interrupted", "cancelled"})


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _step(step_id: str, state: str, hint: str = "") -> dict:
    full = i18n.tr(STEP_LABELS[step_id])
    short_key = STEP_SHORT_LABELS[step_id]
    short = i18n.tr(short_key)
    if short == short_key:          # zh-CN (source language) or an untranslated catalog
        short = full
    return {"id": step_id, "label": full, "short_label": short,
            "state": state, "hint": hint}


#: 运行阶段里「翻译」之外的子步骤：译后确定性检查、独立审校、全书一致性终检。
#: B-134：这些阶段的进度不再冒充「翻译 N%」——步骤条高亮应落在「审校」，进度卡
#: 标题写明当前阶段，分母用**同一阶段**的批次，而不是把「已译 100%」与「检查第
#: 111 批」并排摆着自相矛盾。
_QA_PHASES = frozenset({
    "translation_qa", "translation_review", "translation_repair",
    "final_review",
})


def runtime_phase(runtime: Mapping | None) -> str:
    """当前运行所处的子阶段 id（``translation_generation`` / ``translation_qa`` …）。

    这些 id 由核心的 ``_translation_runtime`` 写进 ``operation_id`` / ``phase``。
    取不到就返回空串（当作「没有可区分的阶段」）。
    """
    runtime = runtime or {}
    raw = runtime.get("runtime") if isinstance(runtime.get("runtime"), Mapping) else runtime
    for source in (runtime, raw):
        if not isinstance(source, Mapping):
            continue
        for key in ("operation_id", "phase", "operation"):
            value = str(source.get(key) or "").strip()
            if value:
                return value
    return ""


def stage_headline(*, runtime: Mapping | None, state: Mapping | None,
                   stage_progress: Mapping | None = None) -> dict:
    """B-134：运行期「当前阶段」的**唯一口径**，供进度卡标题与百分比使用。

    Returned ``label_key`` is the **already-translated** phase label (via
    ``i18n.tr`` literals so every catalog sees it); ``stage`` and ``percent``
    let the step bar, the progress card and the footer share one number.
    """
    runtime = runtime or {}
    state = state or {}
    stage_progress = stage_progress if stage_progress is not None else (
        runtime.get("stage_progress") or {})
    phase = runtime_phase(runtime)
    translated = bool(state.get("p2_done"))
    total = _count(stage_progress.get("total"))
    completed = _count(stage_progress.get("completed"))
    unit = str(stage_progress.get("unit") or "")
    if phase in _QA_PHASES:
        stage = REVIEW
    elif phase in {"translation_generation", "context_build"}:
        stage = TRANSLATE
    elif phase in {"state_commit", "state_commit_done"}:
        # 提交阶段仍属于这一批的翻译收尾：高亮留在翻译，别提前跳到审校。
        stage = TRANSLATE
    else:
        stage = REVIEW if translated else TRANSLATE
    percent = None
    if total and unit == "批次":
        percent = int(round(100 * min(completed, total) / total))
    elif stage == TRANSLATE and translated:
        # 已译完：翻译阶段就是 100%（分母与翻译阶段一致）。
        percent = 100
    label = i18n.tr("译后检查进行中") if stage == REVIEW else i18n.tr("翻译进行中")
    return {"stage": stage, "label_key": label, "percent": percent}


def _translate_step(translated: bool, runtime: Mapping, state: Mapping,
                    *, qa_running: bool = False) -> dict:
    status = str(runtime.get("status") or "")
    pairs = len(state.get("pairs") or [])
    if translated:
        # B-134：已译完但仍在译后检查 / 审校时，翻译这一步保持 DONE、hint 说已译
        # 段数；高亮交给审校一步（见 ``stage_view`` 的 ``qa_running``）。
        return _step(TRANSLATE, DONE, i18n.tr("{v0} 段", v0=pairs) if pairs else "")
    # 步骤条只说「已译 / 总」段数：批次是内部概念，识别页数等细节在运行状态那一行
    # 与运行记录里（acceptance-feedback 第 5 条第 5 点）。学术写作阶段由核心给出
    # 自己的单位进度，照用。
    # B-134：检查 / 审校阶段翻译不再是「当前步」，交给 stage_view 让审校亮起。
    # 注意：批次级检查发生在 `p2_done` 写入之前，所以这里不能要求 ``translated``；
    # 只要运行阶段是 QA/review，翻译一步就不拿 CURRENT（否则它会抢走 current）。
    if qa_running:
        # 已译完的正常完成态；未译完（批次间检查）时翻译仍是「进行中」但不做当前步。
        state_txt = DONE if translated else CURRENT
        return _step(TRANSLATE, state_txt, i18n.tr("{v0} 段", v0=pairs) if pairs else "")
    total, done = _count(runtime.get("progress_total")), _count(runtime.get("progress_completed"))
    if total:
        hint = i18n.tr("{v0}/{v1} {v2}", v0=done, v1=total, v2=i18n.tr("段"))
    else:
        pair_list = state.get("pairs") or []
        total = max(len(state.get("paras") or []), len(pair_list))
        done = sum(1 for pair in pair_list
                   if isinstance(pair, Mapping) and str(pair.get("target") or "").strip())
        hint = i18n.tr("{v0}/{v1} {v2}", v0=f"{done:,}", v1=f"{total:,}",
                       v2=i18n.tr("段")) if total else ""
    step = _step(TRANSLATE, ATTENTION if status in _TROUBLED else CURRENT, hint)
    step["fraction"] = min(done / total, 1.0) if total else 0.0
    return step


def _review_step(translated: bool, review: Mapping, blocking_override: int | None = None) -> tuple[dict, bool]:
    """返回 (步骤, 审校是否已放行)。

    ``blocking_override``：调用方用交付门禁的同一个函数数出来的「未解决阻断项」数量。
    给了就以它为准——审校投影只看得见审校队列自己知道的收据，看不见旧式阻断项，
    两边各数一遍正是 F2 里「审校页说完成、交付页拦住 1 项」的来源。
    """
    if not translated:
        return _step(REVIEW, TODO), False
    readiness = review.get("readiness") or {}
    progress = review.get("progress") or {}
    if not readiness:
        return _step(REVIEW, TODO), False
    failed, stale = _count(progress.get("failed")), _count(progress.get("stale"))
    blocking, missing = _count(progress.get("blocking")), _count(progress.get("missing"))
    if blocking_override is not None:
        blocking = _count(blocking_override)
    if not readiness.get("required") and readiness.get("status") == "not_required":
        # 没启用独立审校也可能有未解决的阻断项（旧的交付门禁仍然看它们）。
        if blocking:
            return _step(REVIEW, ATTENTION, i18n.tr("必须处理 {v0}", v0=blocking)), False
        return _step(REVIEW, SKIPPED, i18n.tr("未启用")), True
    if failed:
        return _step(REVIEW, ATTENTION, i18n.tr("{v0} 段未完成", v0=failed)), False
    if stale:
        return _step(REVIEW, ATTENTION, i18n.tr("{v0} 段需重审", v0=stale)), False
    if blocking:
        return _step(REVIEW, ATTENTION, i18n.tr("必须处理 {v0}", v0=blocking)), False
    if missing:
        return _step(REVIEW, CURRENT, i18n.tr("{v0} 段待审", v0=missing)), False
    skipped = _count(progress.get("skipped"))
    if readiness.get("ready") and skipped:
        return _step(REVIEW, CURRENT,
                     i18n.tr("{v0} 段未送审（只把有风险信号的批次送独立审校）",
                             v0=skipped)), True
    if readiness.get("ready"):
        return _step(REVIEW, DONE), True
    # 审校还没有跑过：数据里没有"缺哪几段"，只能如实说还没审。
    return _step(REVIEW, CURRENT, i18n.tr("尚未审校")), False


def _deliver_step(translated: bool, review_ok: bool, delivery: Mapping,
                  blocking_override: int | None = None) -> dict:
    snapshot = delivery.get("snapshot") or {}
    if snapshot.get("current"):
        version = (snapshot.get("latest") or {}).get("snapshot_version")
        return _step(DELIVER, DONE,
                     i18n.tr("已交付 v{v0}", v0=version) if version is not None
                     else i18n.tr("已交付"))
    if not translated or not review_ok:
        return _step(DELIVER, TODO)
    if delivery.get("can_deliver") and not (blocking_override or 0):
        return _step(DELIVER, CURRENT, i18n.tr("可以交付"))
    if delivery.get("issues") or delivery.get("blocking") or blocking_override:
        return _step(DELIVER, ATTENTION, i18n.tr("有阻断项"))
    return _step(DELIVER, CURRENT)


def _action(review: Mapping, delivery: Mapping, current: str) -> dict | None:
    """推荐动作：只在"人该动手"的阶段给出，运行中不给（运行控制另有位置）。

    ``short_label`` 是顶栏放不下完整的一句时用的短说法。"""
    if current == REVIEW:
        primary = review.get("primary_action") or {}
        kind = str(primary.get("kind") or "")
        if kind == "review_segments" and primary.get("segment_ids"):
            return {"kind": kind, "label": i18n.tr_dynamic(str(primary.get("label") or "")),
                    "short_label": status_text.short_review_label(primary.get("label")),
                    "segment_ids": list(primary["segment_ids"]), "target": REVIEW}
        if kind == "handle_finding":
            return {"kind": kind, "label": i18n.tr_dynamic(str(primary.get("label") or "")),
                    "short_label": status_text.short_review_label(primary.get("label")),
                    "item_id": primary.get("item_id"), "target": REVIEW}
        if kind == "delivery":
            # 审校这边已经没有要做的了，问题在交付门禁上：头部不放主按钮——
            # 否则会落到下面的 "review_all"，把一个 100% 审校完的任务又送去
            # 重跑一遍全部段落（真实模型调用）。入口在交付页的「去处理」。
            return None
        # 审校还没跑过：没有"缺哪几段"的清单，推荐的就是跑一遍全部。
        return {"kind": "review_all", "label": i18n.tr("审校全部段落"),
                "short_label": i18n.tr("全部审校"), "target": REVIEW}
    if current == DELIVER and delivery.get("can_deliver"):
        return {"kind": "deliver", "label": i18n.tr("生成交付"),
                "short_label": i18n.tr("交付译文"), "target": DELIVER}
    return None


def stage_view(*, started: bool, runtime: Mapping | None, state: Mapping | None,
               review: Mapping | None, delivery: Mapping | None,
               terms_blocked: bool = False,
               blocking: int | None = None,
               blocking_state_version: Any = None,
               role_events=None) -> dict:
    """把运行视图 / 审校投影 / 交付预检折成阶段视图。

    ``terms_blocked``：严格术语治理正在拦着翻译（候选术语没冻结）。此时"翻译"一步
    不是在跑，而是在等人去术语页确认。

    ``blocking``：`delivery.unresolved_blocking()` 数出来的未解决阻断项。传了它，
    「审校」与「交付」两步就用**同一个数**说话（F2）；不传则退回各自读投影的老行为。

    返回 ``{"steps": [...], "current": id, "action": {...} | None}``。缺任何一份
    输入都按"没有这方面的信息"处理，不抛异常——这个视图每秒会被重算。
    """
    runtime = runtime or {}
    state = state or {}
    review = review or {}
    delivery = delivery or {}

    prepare = _step(PREPARE, DONE if started else CURRENT)
    if not started:
        steps = [prepare] + [_step(step, LOCKED)
                             for step in (TRANSLATE, REVIEW, DELIVER)]
        return {"steps": steps, "current": PREPARE, "action": None}

    translated = bool(state.get("p2_done"))
    running = str(runtime.get("status") or "") in _RUNNING
    # B-134：译后检查 / 独立审校 / 全书终检子阶段，步骤条高亮落到「审校」。
    # CX-85 阻断 2：批次级检查发生在 `p2_done` 写入**之前**，所以 QA 判定只看运行
    # 阶段 id，**不再**要求 ``translated``（否则检查中步骤条仍亮「翻译」）。
    phase = runtime_phase(runtime)
    qa_running = running and (phase in _QA_PHASES
                              or (not phase and translated))

    translate = _translate_step(translated, runtime, state, qa_running=qa_running)
    if terms_blocked and not translated:
        translate = _step(TRANSLATE, ATTENTION, i18n.tr("待确认术语"))
    review_step, review_ok = _review_step(translated, review, blocking)
    deliver = _deliver_step(translated, review_ok, delivery, blocking)
    if qa_running:
        # 正在译后检查 / 审校：审校一步亮成「当前」，即便审校投影还没给出可审段数。
        # 已经 ATTENTION（有未完成段）时保留那个更强的告警态。
        if review_step["state"] not in (ATTENTION, DONE):
            review_step = {**review_step, "state": CURRENT}
        # 批次间检查时 translation 仍是「进行中」（CURRENT），但它不是当前步：
        # 让 current 稳定落在审校——把 translate 的 CURRENT 降为 TODO 语义会误导，
        # 改为在 current 计算里优先取 review。

    steps = [prepare, translate, review_step, deliver]
    facts: dict[str, Any] = {"blocking_count": blocking}
    if blocking_state_version is not None:
        facts["blocking_state_version"] = blocking_state_version
    step = next_step(state, review=review, delivery=delivery,
                     runtime_status=str(runtime.get("status") or ""),
                     facts=facts)

    if qa_running:
        # 检查 / 审校进行中：当前步就是审校（翻译即便仍是「进行中」也不抢）。
        current = REVIEW
    elif running and stage_headline(runtime=runtime, state=state)["stage"] == TRANSLATE:
        # 正在翻译批次：当前步就是翻译（即便 p2_done 已经为真——批次重译 / 续跑），
        # 不落到交付。
        current = TRANSLATE
    else:
        current = next((s["id"] for s in steps
                        if s["state"] in (CURRENT, ATTENTION)), DELIVER)
    # B-134：运行期进度卡的阶段标题与百分比和步骤条同源（一处算、三处用）。
    headline = stage_headline(runtime=runtime, state=state)
    view = {"steps": steps, "current": current,
            "headline": headline,
            "running": running,
            "next_step": step,
            "action": None if running else _action(review, delivery, current)}
    if role_events is not None:
        from folith import role_events as _role_events
        summary = _role_events.stage_role_summary(
            role_events, runtime=runtime, state=state)
        role_steps = {}
        for step in STEP_IDS:
            info = summary["steps"].get(step) or {}
            artifact = info.get("artifact")
            role_steps[step] = {
                "role": info.get("role") or "",
                "role_label": _role_label(info.get("role")),
                "status": info.get("status") or "",
                "status_label": _role_status_label(info.get("status")),
                "operation": info.get("operation") or "",
                "attempt": info.get("attempt"),
                "batch": info.get("batch"),
                "section_id": info.get("section_id"),
                "active": bool(info.get("active")),
                "event_id": info.get("event_id"),
                "artifact": dict(artifact) if isinstance(artifact, Mapping) else None,
                "artifact_path": _role_artifact_path(artifact),
                "reason": info.get("reason"),
            }
        view["role_steps"] = role_steps
        view["active_roles"] = [
            {"role": item.get("role") or "",
             "role_label": _role_label(item.get("role")),
             "stage": item.get("stage") or "",
             "operation": item.get("operation") or "",
             "attempt": item.get("attempt")}
            for item in summary.get("active_roles") or ()
        ]
    return view


def _role_label(role: str | None) -> str:
    """Localized role name for the step tooltip (empty when none is known)."""
    if not role:
        return ""
    key = {"translator": "翻译", "reviewer": "审校", "repairer": "修复",
           "human": "人工", "deliverer": "交付"}.get(str(role), "")
    return i18n.tr(key) if key else str(role)


def _role_status_label(status: str | None) -> str:
    if not status:
        return ""
    key = {
        "running": "运行中", "completed": "已完成", "failed": "失败",
        "paused": "已暂停", "cancelled": "任务已取消",
        "cancelling": "任务已取消", "interrupted": "已中断",
        "stalled": "已中断", "needs_review": "待审校",
        "rejected": "失败", "skipped": "已完成",
    }.get(str(status), "")
    return i18n.tr(key) if key else str(status)


def _role_artifact_path(artifact: Mapping | None) -> str:
    if not isinstance(artifact, Mapping):
        return ""
    # Only a real, existing file is an artifact entry; a logical ref such as
    # ``v1`` or ``state_journal.jsonl#seq=2`` must not become a fake path.
    return str(artifact.get("path") or "")
