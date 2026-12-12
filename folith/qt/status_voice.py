"""状态措辞的**唯一出口**：一句话 + 一种语气 + 一个进度。

为什么有这个模块
----------------
审查（2026-11-04，F4）记录：同一个「待审校」在首页卡片上是**绿色**、在工作台阶段条
上是**琥珀色**、在项目页上是**灰色**。根因不是配色，是四个地方各自维护了一套
「标签 → 颜色」：

* ``views.TASK_STATUS_TONES``（任务标签 → ok/warn/danger/info/muted）
* ``views.RUNTIME_STATUS_TONES``（运行标签 → 同一套旧词汇）
* ``views._TaskCard`` 里又用当前**这一次运行**的语气覆盖任务语气（运行跑完了 = 绿色，
  哪怕任务本身还在「待审校」）
* ``projects_view`` 用 ``"交付" in status`` 这样的子串判断

这个模块把它们收成一份：**任务语气只看任务状态，运行状态只能把语气往「需要处理」推，
永远不能把未完成的任务推成绿色。**

两套词汇的关系
--------------
界面配色只有五种语气（``theme.STATUS_TONES``：active / attention / done / error / idle）。
旧的六词词汇（ok / warn / danger / info / brand / muted）仍被 QSS 的
``#coverStatus[state=…]`` 与 ``Chip(tone=…)`` 使用，所以这里保留 ``qss_state`` 字段，
但**判定只做一次**，映射是单向的 :data:`QSS_TO_TONE`。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import i18n

#: 界面配色的五种语气（与 ``theme.STATUS_TONES`` 的键一一对应）。
ACTIVE, ATTENTION, DONE, ERROR, IDLE = "active", "attention", "done", "error", "idle"
TONES = (ACTIVE, ATTENTION, DONE, ERROR, IDLE)

#: 旧词汇 → 新语气。只朝一个方向走：新语气**不**反推旧词汇。
QSS_TO_TONE = {"ok": DONE, "warn": ATTENTION, "danger": ERROR,
               "info": ACTIVE, "brand": ACTIVE, "muted": IDLE}
TONE_TO_QSS = {DONE: "ok", ATTENTION: "warn", ERROR: "danger",
               ACTIVE: "info", IDLE: "muted"}

#: ``core.task_status_label()`` 能给出的全部标签 -> 旧词汇色调。
#: **顺序即优先级**：``工作版本已偏离冻结交付 v2`` 里也含「已冻结交付」三个字，
#: 若先匹配「已冻结交付」就会把「偏离」显示成成功的绿色。
TASK_STATUS_TONES: tuple[tuple[str, str], ...] = (
    ("无法读取", "danger"),
    ("工作版本已偏离冻结交付", "warn"),
    ("已冻结交付", "ok"),
    ("可以冻结交付", "ok"),
    ("待审校", "warn"),
    ("待学术复核", "warn"),
    ("待术语确认", "warn"),
    ("暂不满足交付条件", "warn"),
    ("处理中断", "warn"),
    ("待处理", "muted"),
)

#: ``job_repository`` 的 ``headline_status`` 标签 -> 运行状态芯片的旧词汇色调。
#: 需要用户注意的状态（暂无运行信号 / 未完成 / 待术语确认）不能是中性灰。
RUNTIME_STATUS_TONES: dict[str, str] = {
    "已完成": "ok",
    "正在运行": "info",
    "正在恢复任务": "info",
    "正在取消": "warn",
    "正在暂停": "warn",
    "已暂停": "warn",
    "上次运行已中断": "warn",
    "未完成": "warn",
    "待术语确认": "warn",
    "暂无运行信号": "danger",
    "当前步骤失败": "danger",
    "任务已取消": "muted",
    "空闲": "muted",
}

#: 运行状态里**只说明"这一次运行结束了"**的取值：它们不构成任务完成的证据，
#: 因此不能让任务语气变成绿色（F4 的根因）。
RUN_FINISHED: frozenset[str] = frozenset({"completed", "done", "idle"})
#: 运行状态里说明「有事要人看」的取值：把语气往上推到 attention。
RUN_TROUBLED: frozenset[str] = frozenset(
    {"failed", "stalled", "interrupted", "cancelled", "unreadable"})
#: 运行状态里仍在动的取值：语气是 active。
RUN_MOVING: frozenset[str] = frozenset(
    {"running", "pausing", "cancelling", "resume_requested", "starting",
     "queued", "waiting", "waiting_external", "waiting_manual", "retrying"})


def tone_for_label(label: str) -> str:
    """任务状态标签 -> 旧词汇色调（未知标签按中性处理）。"""
    text = str(label or "")
    for needle, tone in TASK_STATUS_TONES:
        if needle in text:
            return tone
    return "muted"


def theme_tone(label_tone: str) -> str:
    """旧词汇色调 -> 五种语气之一。"""
    return QSS_TO_TONE.get(str(label_tone or ""), IDLE)


def tone_for_run_state(runtime_status: str, *, active: bool = False) -> str:
    """运行状态（``runtime_status`` 的原始值）-> 五种语气之一。

    这是「这一次运行现在怎么样」，不是「这个任务走到哪一步」。两者都要说的时候，
    用 :func:`voice_for_row` 合并，不要各自去改卡片的颜色。
    """
    status = str(runtime_status or "")
    if status == "unreadable":
        return ERROR
    if status in RUN_TROUBLED:
        return ATTENTION if status != "failed" else ERROR
    if active or status in RUN_MOVING:
        return ACTIVE
    return IDLE


def escalate(tone: str, runtime_status: str, *, active: bool = False) -> str:
    """把任务语气与运行语气合并成**一个**语气。

    规则（F4 的验收口径）：

    * 任务说「未完成」时，运行跑完**不等于**任务完成——运行状态不能把语气变绿；
    * 运行失败 / 停止响应 / 无法读取 -> 至少 attention（失败为 error）；
    * 运行中 -> 只有任务本身还没给结论时才说 active。
    """
    base = str(tone or IDLE)
    run_tone = tone_for_run_state(runtime_status, active=active)
    if base == ERROR:
        return ERROR
    # 运行失败 / 停止响应**必须**压过任务语气：以前 `done` 直接返回，于是
    # 「可以冻结交付 + 当前步骤失败」显示成绿字写失败（审查 F4 反例）。
    if run_tone in (ERROR, ATTENTION):
        return run_tone
    if base == DONE:
        # 已冻结的任务又跑起来了（重译 / 重跑审校）：语气跟着"正在动"，
        # 否则就是绿字写「正在生成」（2026-11-04 复审 F4 剩余项）。
        return ACTIVE if run_tone == ACTIVE else base
    if run_tone == ACTIVE and base == IDLE:
        return ACTIVE
    return base


@dataclass(frozen=True)
class TaskStatusCopy:
    """One canonical task status: visible words, tone and the consequence.

    ``label`` is localized here; the detail explains what the status means for
    the next action, so the task card and the workbench header say the same
    thing instead of one showing a coverage percentage and the other a review
    warning (#897).
    """

    key: str
    label: str
    tone: str
    qss_state: str
    detail: str = ""
    deliverable: bool = False


#: Canonical ``core.task_status_label`` labels -> stable key.  Order matters:
#: 「工作版本已偏离冻结交付」 also contains 「已冻结交付」.  The tone itself
#: stays in :data:`TASK_STATUS_TONES` — one tone map for every surface.
_TASK_COPY: tuple[tuple[str, str], ...] = (
    ("无法读取", "unreadable"),
    ("工作版本已偏离冻结交付", "diverged"),
    ("已冻结交付", "frozen"),
    ("可以冻结交付", "ready"),
    ("待审校", "review"),
    ("待学术复核", "academic"),
    ("待术语确认", "terms"),
    ("暂不满足交付条件", "blocked"),
    ("处理中断", "interrupted"),
    ("待处理", "pending"),
)


def task_status_copy(label: str, *, blocking: int = 0) -> TaskStatusCopy:
    """The one status -> words/tone/consequence mapping (#897).

    Unknown labels keep the old tone fallback and are shown verbatim, so a new
    core status can never become invisible; it just does not get an extra
    explanation until it is added here.
    """
    raw = str(label or "").strip()
    key = "unknown"
    for needle, candidate in _TASK_COPY:
        if needle in raw:
            key = candidate
            break
    tone = theme_tone(tone_for_label(raw))
    detail = ""
    if key == "frozen":
        detail = i18n.tr("已生成不可变交付版本；继续编辑会形成偏离冻结交付的工作版本。")
    elif key == "diverged":
        detail = i18n.tr("工作版本已偏离冻结交付；重新冻结后才能交付。")
    elif key == "ready":
        detail = i18n.tr("译文与审校已就绪，可以冻结交付。")
    elif key == "review":
        count = max(0, int(blocking or 0))
        detail = (i18n.tr("还有 {v0} 个问题待处理；处理完才能冻结交付。", v0=count)
                  if count else i18n.tr("审校尚未完成；完成后才能冻结交付。"))
    elif key == "blocked":
        detail = i18n.tr("交付条件尚未满足，请按检查结果处理。")
    return TaskStatusCopy(
        key=key, label=i18n.tr_dynamic(raw) or "—", tone=tone,
        qss_state=TONE_TO_QSS[tone], detail=detail,
        deliverable=key in {"ready", "frozen"})


#: Last live delivery-preview label per job.  The home card has no preview, so a
#: real-time workbench preview is remembered here and reused by the card while
#: its summary/version/snapshot key still matches; otherwise the card falls back
#: to the summary.
_PREVIEW_STATUS: dict[str, tuple[str, str, str, bool, str]] = {}


def clear_effective_status_cache(job_id: str = "") -> None:
    """Drop remembered preview labels (task switch/delete and tests)."""
    if job_id:
        _PREVIEW_STATUS.pop(str(job_id), None)
    else:
        _PREVIEW_STATUS.clear()


def snapshot_status_label(summary_label: str, snapshot_version: Any = None,
                          snapshot_current: bool = False,
                          diverged: bool = False) -> str:
    """Apply the same snapshot/divergence override the task-card summary uses."""
    if snapshot_version is None or str(snapshot_version).strip() == "":
        return str(summary_label or "")
    version = str(snapshot_version).strip()
    if diverged:
        return f"工作版本已偏离冻结交付 v{version}"
    if snapshot_current:
        return f"已冻结交付 v{version}"
    return str(summary_label or "")


def effective_task_status(*, summary_label: str, preview_label: str = "",
                          blocking: int = 0, job_id: str = "",
                          version: str = "", snapshot_version: Any = None,
                          diverged: bool = False,
                          clear_preview: bool = False) -> TaskStatusCopy:
    """The one effective status used by both the task card and workbench header (#897).

    A live delivery preview wins when present; without it the persisted summary
    is the fallback.  The preview is remembered per job so the home card can use
    the same label after the workbench has computed it, instead of continuing to
    render the older summary label.  The preview cache is keyed by the job,
    summary/version and snapshot/divergence so a task switch or a newly frozen
    snapshot cannot reuse another state's label.
    """
    summary = str(summary_label or "")
    preview = str(preview_label or "")
    version = str(version or "")
    key = str(job_id or "")
    snapshot_key = "" if snapshot_version is None else str(snapshot_version)
    if preview:
        if key and preview != summary:
            _PREVIEW_STATUS[key] = (summary, version, snapshot_key,
                                    bool(diverged), preview)
        elif key:
            _PREVIEW_STATUS.pop(key, None)
        return task_status_copy(preview, blocking=blocking)
    if key and clear_preview:
        # The workbench explicitly has no live preview: do not resurrect it.
        _PREVIEW_STATUS.pop(key, None)
    cached = _PREVIEW_STATUS.get(key) if key else None
    if (cached is not None and cached[0] == summary
            and cached[1] == version and cached[2] == snapshot_key
            and cached[3] is bool(diverged)):
        return task_status_copy(cached[4], blocking=blocking)
    return task_status_copy(summary, blocking=blocking)


def attention_issue_count(state: Any, job_id: str = "",
                          active: bool | None = None) -> int:
    """The category count the task list shows, so card and workbench agree (#897).

    ``task_attention.state_facts`` is the same source as the summary's
    ``attention_count``; recovery attention adds one only when the task is no
    longer running, matching ``read_models._summary_row``.  ``active`` may be
    supplied by a caller that already knows the runtime state; otherwise it is
    read from the runtime view.
    """
    from folith.application.task_attention import state_facts

    count = int(state_facts(state or {}).get("attention_count") or 0)
    if not job_id:
        return count
    import core

    if active is None:
        try:
            runtime = core.read_runtime_view(str(job_id))
            status = str((runtime or {}).get("runtime_status") or "")
        except Exception:  # noqa: BLE001 - count must not break the list
            status = ""
        active = status in getattr(core, "RUNTIME_ACTIVE_STATUSES", ())
    recovery = core.recovery_summary(str(job_id), state or {})
    if (recovery.get("current_batch") or recovery.get("can_resume")) and not active:
        count += 1
    return count


def workbench_status_copy(state: Any, preview: Any, job_id: str = "") -> TaskStatusCopy:
    """Build the workbench header copy from the same inputs as the task card."""
    import core

    preview = preview if isinstance(preview, dict) else {}
    snapshot = preview.get("snapshot") if isinstance(preview.get("snapshot"), dict) else {}
    if not snapshot and job_id:
        try:
            snapshot = core.delivery_snapshot_status_light(str(job_id)) or {}
        except Exception:  # noqa: BLE001 - decoration must not break the header
            snapshot = {}
    latest = snapshot.get("latest") if isinstance(snapshot.get("latest"), dict) else {}
    snapshot_version = latest.get("snapshot_version")
    snapshot_current = bool(snapshot.get("current"))
    diverged = bool(snapshot.get("diverged"))
    summary = core.task_status_label(state or {})
    base = snapshot_status_label(summary, snapshot_version,
                                 snapshot_current, diverged)
    # The frozen/diverged snapshot is the canonical task status; a live delivery
    # preview only overrides it when there is no authoritative frozen label.
    authoritative = (snapshot_version is not None
                     and (snapshot_current or diverged))
    preview_label = "" if authoritative else str(preview.get("status_label") or "")
    return effective_task_status(
        summary_label=base, preview_label=preview_label,
        blocking=attention_issue_count(state, job_id),
        job_id=job_id, version=str((state or {}).get("updated_at") or ""),
        snapshot_version=snapshot_version, diverged=diverged,
        clear_preview=True)


#: Task tones -> the run-status group's QSS tone vocabulary.
_RUN_TONE = {DONE: "done", ATTENTION: "stalled", ERROR: "failed",
             ACTIVE: "running", IDLE: "idle"}


def finished_run_line(copy: TaskStatusCopy, fallback_tone: str,
                      fallback_line: str) -> tuple[str, str]:
    """A finished run's header line: the task status, not just "done" (#897).

    A run finishing only means this invocation ended.  The workbench header used
    to stop at 「已完成」 even while the task card said 「待审校」; both now read
    the same :func:`task_status_copy`.  Unknown labels keep the old run line.
    """
    if copy.key == "unknown":
        return fallback_tone, fallback_line
    # Done states already say everything in the label; keep the header short.
    # Attention/error states append the consequence the task card cannot show.
    line = (f"{copy.label} · {copy.detail}"
            if copy.detail and copy.tone != DONE else copy.label)
    return _RUN_TONE.get(copy.tone, fallback_tone), line


@dataclass(frozen=True)
class Voice:
    """一条状态该怎么说：文案、语气、进度、以及是否还在动。"""

    label: str
    tone: str                       # 五种语气之一（theme.STATUS_TONES 的键）
    qss_state: str                  # 旧词汇，QSS 的 [state=…] 与 Chip(tone=…) 用
    progress: int | None = None     # 0..100；None = 这个状态没有进度可言
    running: bool = False
    blocking: int = 0               # 未解决的阻断级问题数（F2：四处共用同一个数）
    anchor: int | None = None       # 第一处阻断所在段号（0-based），用于「去处理」
    #: 运行语气（running / waiting / retrying / stalled / failed / paused / done /
    #: idle）。进度条的颜色仍跟着**这一次运行**走，任务语气的判定走 ``tone``。
    run_state: str = "idle"
    #: #897: the shared consequence line and canonical status key.
    detail: str = ""
    status_key: str = ""



#: 这些运行语气下，卡片说的是**这一次运行**在做什么；其余情况说的是任务状态。
RUN_STATES_THAT_SPEAK = frozenset(
    {"running", "waiting", "retrying", "stalled", "failed", "paused"})


def voice_for_row(row: Any, *, run_line: str = "", run_state: str = "",
                  progress: int | None = None, preview_label: str = "") -> Voice:
    """任务库列表行（卡片 / 表格 / 项目页任务行）的唯一语气判定。

    ``run_line`` / ``run_state``：调用方从运行视图算出来的「这一次运行」的说法。
    它们只在运行中 / 出问题时替换**文案**，永远不改变任务语气——这正是 F4 要求的分离。
    """
    status_label = str(getattr(row, "status_label", "") or "")
    runtime_status = str(getattr(row, "runtime_status", "") or "")
    active = bool(getattr(row, "active", False))
    blocking = int(getattr(row, "attention_count", 0) or 0)
    copy = effective_task_status(
        job_id=str(getattr(row, "job_id", "") or ""),
        summary_label=status_label, preview_label=preview_label,
        version=str(getattr(row, "updated_at", "") or ""),
        snapshot_version=getattr(row, "snapshot_version", None),
        diverged=bool(getattr(row, "diverged", False)),
        blocking=blocking)
    tone = escalate(copy.tone, runtime_status, active=active)
    state = str(run_state or ("failed" if runtime_status == "failed" else "")).strip()
    text = copy.label
    if state in RUN_STATES_THAT_SPEAK and str(run_line or "").strip():
        text = str(run_line).strip()
    return Voice(label=text or "—",
                 tone=tone,
                 qss_state=TONE_TO_QSS[tone],
                 progress=progress,
                 running=active or runtime_status in RUN_MOVING,
                 run_state=state or "idle",
                 detail=copy.detail,
                 status_key=copy.key)


def voice_for_segment(row: Any) -> Voice:
    """一段（段落网格 / 检查器）的语气。已审校 = done；草稿基于旧译文 = attention；
    待翻译 / 已排除 = idle；其余（待审校、人工修改）= active。"""
    if getattr(row, "stale_draft", False):
        tone = ATTENTION
    elif (getattr(row, "excluded", False)
          or str(getattr(row, "status", "") or "") in (i18n.tr("待翻译"), i18n.tr("已排除"))):
        tone = IDLE
    elif str(getattr(row, "status", "") or "") == i18n.tr("已审校"):
        tone = DONE
    else:
        tone = ACTIVE
    return Voice(label=str(getattr(row, "status", "") or ""), tone=tone,
                 qss_state=TONE_TO_QSS[tone])
