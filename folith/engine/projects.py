"""Split out of core.py.

Moved verbatim out of ``core.py``; ``core`` re-exports every public and private
name defined here.  Anything still owned by ``core`` is read late-bound through
``_c`` so that tests (and callers) that patch ``core.X`` keep working.
"""

import json
import shutil
import threading
import time
from datetime import datetime
from datetime import timezone
from folith import job_lock as _job_lock
from folith import project as _project
from folith import store_lock as _store_lock
from folith import translation_memory as _tm_scope
from folith.engine import tm_persistence as _tm_persistence
from folith.engine.locks import _serialized_job_mutation
from folith.engine.locks import _serialized_project_mutation
from folith.engine.locks import job_state_mutation_lock
from folith.engine.locks import project_mutation_lock
from folith.engine.tm_store import _migrate_legacy_system_tm
from folith.engine.tm_store import _tm_eligible
from folith.engine.tm_store import copy_system_tm_to_project
from folith.engine.tm_store import state_target_lang
from folith.engine._link import core as _c


# 向后兼容别名（旧名字里的"默认项目"现在叫系统工作区「未分类」）。
copy_default_tm_to_project = copy_system_tm_to_project


def system_project_id():
    """系统工作区「未分类」的 UUID。"""
    return _project.SYSTEM_PROJECT_ID


def is_system_project_id(project_id):
    return _project.is_system_project_id(project_id)


def is_system_project(project):
    return _project.is_system_project(project)


def resolved_project_id(state):
    """任务所属项目 ID；**永远返回一个真实项目 UUID，或空字符串**。

    三种输入被刻意区分开，因为它们语义不同：

    - 字段缺失：迁移前创建的旧任务 -> 归入系统工作区「未分类」；
    - 显式 `None` / 空字符串：用户选择了「未分类」-> 同样是系统工作区。
      这是产品模型允许的状态，且**它仍然是一个真实的容器**：未分类的任务
      与普通项目走同一套读写，因此"打开项目"不会撞上不存在的记录；
    - 其它值：可能是历史别名 `"default"`（旧版本的虚拟 project id）或旧版本
      按名称派生的 slug。两者都经 `canonical_project_id` 归一，`"default"`
      收敛到系统项目 UUID，旧 slug 原样保留以便仍能打开旧项目记录。

    重要：本函数**不做磁盘 I/O**，"未分类"的落盘由变更路径
    （`ensure_system_project`）负责，读取路径保持无副作用。
    """
    raw = state or {}
    if "project_id" not in raw:
        return _project.SYSTEM_PROJECT_ID
    value = raw.get("project_id")
    if value is None or not str(value).strip():
        return _project.SYSTEM_PROJECT_ID
    return _project.canonical_project_id(value)


def list_projects():
    """列出磁盘上的项目（含系统工作区）。

    **纯读取：不创建任何东西。** 系统工作区由变更路径（创建项目、归档任务、
    提升记忆）通过 `ensure_system_project()` 落盘；只读展示用
    `system_project_view()` 在内存中给出。
    """
    return _project.list_projects(_c.OUTPUT_DIR)


def project_sections():
    """界面用的分区视图：{system, active, archived}（同一次扫盘的分区）。"""
    return _project.split_projects(list_projects())


def system_project_view():
    """系统工作区「未分类」的只读表示：磁盘上没有时也在内存中给出。

    它带真实 UUID 与 `is_system=True`，因此界面渲染、路由、任务归属都能直接
    使用，不需要先写文件，也不会出现"虚拟 project id"。
    """
    existing = load_project(_project.SYSTEM_PROJECT_ID)
    return existing if existing is not None else _project.empty_system_project()


# 向后兼容别名：旧名字里的「默认项目」现在叫系统工作区「未分类」。
default_project_view = system_project_view


def ensure_default_project():
    """兼容别名：把系统工作区落盘（旧名字）。"""
    return ensure_system_project()


def ensure_system_project():
    """把系统工作区落盘（幂等）。只有变更路径调用它。"""
    _project.migrate_legacy_layout(_c.OUTPUT_DIR)
    with project_mutation_lock(_project.SYSTEM_PROJECT_ID):
        _project.ensure_system_project(_c.OUTPUT_DIR)
    _migrate_legacy_system_tm()
    return system_project_view()


def list_active_projects():
    """活动项目 + 系统工作区（不含已归档）：新建任务与选择器用它。"""
    return [p for p in list_projects() if not p.get("archived_at")]


def list_active_project_options():
    """活动项目选项，**始终包含系统工作区**（只读，不落盘）。

    系统工作区是「未分类」这个真实选择的落点：磁盘上还没有它的记录时，
    也在内存中作为一项给出，界面因此不会少一个选项、也不会多一个假项目。
    """
    projects = list_active_projects()
    if not any(_project.is_system_project(p) for p in projects):
        projects = [_project.empty_system_project(), *projects]
    return projects


def find_project_by_name(name, *, exclude=""):
    """按显示名称查找项目（读取路径）。名称不是主键，仅用于人工输入入口。"""
    return _project.find_by_name(list_projects(), name, exclude=exclude)


def validate_project_name(name, *, exclude=""):
    """校验项目显示名称；返回清理后的名称，不合法时抛 ValueError。

    名称不是主键，但仍然要唯一：项目页与 picker 都用名称做人工入口，
    重名会让"选哪个项目"变成猜谜。
    """
    cleaned = str(name or "").strip()
    if not cleaned:
        raise ValueError("项目名称不能为空")
    if len(cleaned) > _c.PROJECT_NAME_LIMIT:
        raise ValueError(f"项目名称最多 {_c.PROJECT_NAME_LIMIT} 个字符")
    if cleaned.casefold() == _project.SYSTEM_PROJECT_NAME.casefold():
        raise ValueError(f"「{_project.SYSTEM_PROJECT_NAME}」是系统工作区名称，"
                         "不能用作项目名称")
    if existing := find_project_by_name(cleaned, exclude=exclude):
        raise ValueError(f"已存在同名项目「{existing['name']}」")
    return cleaned


def _create_project_record(project):
    """Create a brand-new project record under its transaction lock.

    Creation is a separate path from :func:`save_project` on purpose: an update
    must never be able to re-create a project another surface deleted, while a
    genuine create must still be able to write a directory that does not exist
    yet.
    """
    project_id = str((project or {}).get("project_id") or "")
    if not project_id:
        raise ValueError("项目记录缺少 project_id")
    with project_mutation_lock(project_id):
        return _project.save_project(_c.OUTPUT_DIR, project)


def create_project(name, description="", *, source_lang="", target_lang=""):
    """创建项目；返回项目记录。

    ID 是现场生成的 UUIDv4，**不由名称派生**：改名不换 ID，同名不同项目也不会
    互相覆盖。名称仍要求唯一（人工入口用名称检索）。

    创建过程持有固定名字的跨进程锁（``projects/.locks/create.project.lock``），
    锁内重新校验名称唯一性后再写入新项目记录；并发创建同名项目时只有一个会
    成功，其余得到同名 ``ValueError``。记录本身仍在新项目自己的事务锁内写入
    （:func:`_create_project_record`）。
    """
    lock_path = _store_lock.project_lock_path(
        _project.projects_root(_c.OUTPUT_DIR), "create")
    with _store_lock.mutation_lock(lock_path, purpose="项目列表"):
        cleaned = validate_project_name(name)
        project = _project.empty_project(
            _project.new_project_id(), cleaned,
            description=str(description or "").strip()[:_c.PROJECT_DESCRIPTION_LIMIT])
        project["source_lang"] = str(source_lang or "").strip()
        project["target_lang"] = str(target_lang or "").strip()
        return _create_project_record(project)


def load_project(project_id):
    """按 ID 读取项目；不存在时返回 None（读取路径不创建任何东西）。"""
    return _project.load_project(_c.OUTPUT_DIR, project_id)


def save_project(project):
    """Persist an **existing** project record inside its transaction lock.

    The existence re-check under the lock is what makes a concurrent delete
    deterministic: a save that loaded the record before the delete cannot
    resurrect it — it fails with an actionable error instead.  Creating a new
    project goes through :func:`create_project` (the system workspace may be
    created implicitly, because its id is fixed and its record is legitimately
    allowed not to exist on disk yet).
    """
    project_id = str((project or {}).get("project_id") or "")
    if not project_id:
        raise ValueError("项目记录缺少 project_id")
    with project_mutation_lock(project_id):
        if (not _project.is_system_project_id(project_id)
                and load_project(project_id) is None):
            raise ValueError("项目已被删除，本次修改未生效。")
        return _project.save_project(_c.OUTPUT_DIR, project)


def require_project(project_id):
    """按 ID 读取项目；不存在时抛带原因的 ValueError。

    系统工作区在磁盘上还没有记录时返回内存视图——它的 ID 是固定 UUID，
    "记录还没落盘"不等于"项目不存在"。
    """
    if not str(project_id or "").strip():
        raise ValueError("必须指定项目")
    if _project.is_system_project_id(project_id):
        record = load_project(_project.SYSTEM_PROJECT_ID)
        return record if record is not None else system_project_view()
    project = load_project(project_id)
    if project is None:
        raise ValueError(f"项目不存在：{project_id}")
    return project


@_serialized_project_mutation
def rename_project(project_id, name):
    """改名（**不改 ID**）。返回更新后的项目。"""
    project = require_project(project_id)
    cleaned = validate_project_name(name, exclude=project["project_id"])
    return save_project(_project.set_metadata(project, name=cleaned))


@_serialized_project_mutation
def update_project(project_id, *, name=None, description=None):
    """更新项目基本信息（名称 / 描述）。名称变化走同一套唯一性校验。"""
    project = require_project(project_id)
    cleaned = None
    if name is not None:
        cleaned = validate_project_name(name, exclude=project["project_id"])
    updated = _project.set_metadata(project, name=cleaned, description=description)
    return save_project(updated)


@_serialized_project_mutation
def archive_project(project_id, archived=True):
    """归档 / 恢复项目。归档可恢复，不删除任务，也不删除项目记忆。

    系统工作区一律拒绝归档——这项保护先于磁盘状态判断，不能因为"记录还不存在"
    而失效。
    """
    if _project.is_system_project_id(project_id):
        raise ValueError(f"「{_project.SYSTEM_PROJECT_NAME}」是系统工作区，不能归档")
    project = load_project(project_id)
    if project is None:
        raise ValueError(f"项目不存在：{project_id}")
    return save_project(_project.set_archived(project, bool(archived)))


@_serialized_project_mutation
def restore_project(project_id):
    """恢复已归档项目（`archive_project(id, False)` 的语义化入口）。"""
    return archive_project(project_id, False)


def project_for_job(job_id, state=None):
    """返回任务所属项目；任务不存在时返回 None。

    **每个任务都属于某个真实项目**：没有归属的任务属于系统工作区「未分类」，
    因此这里返回的是带真实 UUID 的记录（磁盘上还没落盘时给出内存只读视图），
    而不是 None。调用方因此可以直接用 `project["project_id"]` 打开项目详情，
    不会撞上"项目不存在"。

    **纯读取**：不创建文件。需要真正落盘的地方（提升记忆、归档任务）会自己调用
    `ensure_system_project()`。
    """
    state = state if state is not None else _c.load_job_state(job_id)
    if state is None:
        return None
    project_id = resolved_project_id(state)
    if not str(project_id or "").strip():
        return None
    project = load_project(project_id)
    if project is not None:
        return project
    if _project.is_system_project_id(project_id):
        return system_project_view()
    return None


def task_project_id_for_new_job(chosen_project):
    """新建任务落盘前的归属校验：**项目记录已不存在时按未分类处理**。

    返回 `(project_id_or_None, stale)`；`stale=True` 表示上下文里的项目已经没了，
    调用方负责如实告知用户（绝不静默改写归属）。

    为什么必须校验：任务归属的唯一来源是界面的 Project Context，而那个值活在
    session 里。删除可能发生在**另一个会话/标签页**，`_reload_project_state` 只清理
    执行删除的那一个会话。少了这一步，任务会带着一个永远解析不出项目的
    project_id 落盘，变成历史页上一张"不在任何项目下"的孤儿卡片
    （实测：两次孤儿任务的目录创建时间分别在其项目被删之后 29 秒与 13 秒）。

    纯读取：只查项目记录是否存在，不创建、不写入。空值 / 系统工作区一律归一成
    `None`（显式 null = "用户没有选择长期归属"，见 `resolved_project_id`）。
    """
    value = str(chosen_project or "").strip()
    if not value or _project.is_system_project_id(value):
        return None, False
    if load_project(value) is None:
        return None, True
    return value, False


def resolve_project_ref(project_id_or_name, *, create=False, description=""):
    """把"项目 ID 或名称"解析成真实项目记录。

    - 命中 ID（含历史别名 `default` -> 系统工作区）→ 直接返回；
    - 命中名称 → 返回同名项目（名称只是人工入口，解析后一律改用 ID）；
    - 都没命中：`create=True` 时新建一个 UUID 项目，否则抛 ValueError。
    """
    label = str(project_id_or_name or "").strip()
    if not label:
        raise ValueError("必须指定项目")
    if _project.is_system_project_id(label):
        return ensure_system_project()
    direct = load_project(label)
    if direct is not None:
        return direct
    if by_name := find_project_by_name(label):
        return by_name
    if create:
        return create_project(label, description=description)
    raise ValueError(f"项目不存在：{label}")


@_serialized_job_mutation
def assign_job_to_project(job_id, project_id_or_name):
    """把任务归入项目（人工动作）。

    参数是项目 ID 或项目名称：名称经 `find_project_by_name` 解析成 ID 之后
    一律用 ID 落盘。**不会**因为"名称没命中"就静默新建项目——那会让一次误输入
    产生一个幽灵项目；确实要新建请用 `create_project`。
    """
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    project = resolve_project_ref(project_id_or_name)
    state["project_id"] = project["project_id"]
    _c.save_job_state(job_id, state)
    return project


def list_project_jobs(project_id):
    """项目的任务列表：由各任务的 project_id 派生，不另存一份 job_ids。

    系统工作区的列表包含所有"没有归属"的任务（字段缺失、显式 null、
    历史别名 `default`），因为它就是这些任务的容器。
    """
    target = _project.canonical_project_id(project_id) \
        if str(project_id or "").strip() else _project.SYSTEM_PROJECT_ID
    return [job for job in _c.list_jobs()
            if resolved_project_id(job["state"]) == target]


def list_unassigned_jobs():
    """未分类任务（系统工作区「未分类」里的任务）。"""
    return list_project_jobs(_project.SYSTEM_PROJECT_ID)


def project_name_for_id(project_id):
    """项目 ID 的可读名称；找不到记录时如实说「未知项目」。

    空值 / 历史别名 `default` 都指向系统工作区，因此返回「未分类」——这正是
    "所有没有 projectId 的任务归入系统项目"的直接体现。
    """
    if not str(project_id or "").strip():
        return _project.SYSTEM_PROJECT_NAME
    project = load_project(project_id)
    if project is None and _project.is_system_project_id(project_id):
        project = system_project_view()
    return str(project["name"]) if project else "未知项目"


def assign_jobs_to_project(job_ids, project_id_or_name, *,
                           move_translations=False):
    """把一个或多个任务移入项目（人工动作，支持批量）。

    - 正在运行的任务会被跳过：它已经读过某个项目的记忆，中途改归属会让同一个
      任务在两套记忆之间漂移；
    - 只改变归属。`move_translations=True` 时额外把该任务**已审校**的译文并入
      目标项目的翻译记忆——只增不改，不覆盖目标项目已有的译法；
    - 不迁移术语或风格：那些需要通过 Memory gate 显式提升
      （`promote_job_to_project`）。

    返回 {"project", "moved", "skipped", "tm_added"}。
    """
    target = resolve_project_ref(project_id_or_name, create=True)

    moved, skipped, tm_added = [], [], 0
    target_tm = _c.load_tm(target["project_id"])
    for job_id in job_ids or []:
        # One task at a time, each under its own store lock: a batch move can
        # never lose a concurrent edit to a task in the list, and it never holds
        # more than one task lock (so no lock-ordering cycle is possible).
        with job_state_mutation_lock(job_id):
            state = _c.load_job_state(job_id)
            if state is None:
                skipped.append({"job_id": job_id, "reason": "任务不存在"})
                continue
            if resolved_project_id(state) == target["project_id"]:
                skipped.append({"job_id": job_id, "reason": "已在该项目中"})
                continue
            if _c.job_is_active(job_id, state):
                skipped.append({"job_id": job_id, "reason": "任务正在运行，无法改归属"})
                continue
            if move_translations:
                job_lang = state_target_lang(state)
                for pair in state.get("pairs") or []:
                    source = str(pair.get("source") or "")
                    target_text = str(pair.get("target") or "")
                    if not pair.get("reviewed") or not _tm_eligible(source, target_text):
                        continue
                    key = _c.tm_scope_key(job_lang, source)
                    if not key:
                        continue  # 目标语言无法证明：不迁移记忆，也不猜
                    if key in target_tm:
                        continue  # 目标项目已有该语言下的译法：不覆盖
                    _c.tm_put(target_tm, source, target_text, job_lang)
                    tm_added += 1
            state["project_id"] = target["project_id"]
            _c.save_job_state(job_id, state)
            moved.append(job_id)
    if tm_added:
        _c.save_tm(target_tm, target["project_id"])
    return {"project": target, "moved": moved, "skipped": skipped,
            "tm_added": tm_added}


def promote_job_to_project(job_id, *, actor="user", state=None, report=None):
    """把任务中**已被人工确认**的知识提升进项目记忆（Memory gate）。

    只提升：locked 术语、confirmed 风格规则、human 决定与其授权记录。
    候选术语与未审校输出一律留在任务里。

    任务不属于任何项目时抛 `ValueError`：提升是把知识写进某个容器，静默落到
    默认项目会让用户在不知情的情况下污染另一个项目。
    `report` 若传入，会写入判断的跳过/变更条数（``judgments_skipped`` /
    ``judgments_changed``），供结果提示使用。
    """
    state = state if state is not None else _c.load_job_state(job_id)
    if state is None:
        return None
    project = project_for_job(job_id, state)
    if project is None or _project.is_system_project(project):
        raise ValueError("这个任务还没有归入任何项目；请先把任务移入一个项目。")

    with project_mutation_lock(project["project_id"]):
        # Re-read inside the lock: the merge must be applied to the *current*
        # project record, never to a copy read before the lock was taken.
        current = project_for_job(job_id, state) or project
        frozen = state.get("glossary_frozen") or {}
        glossary_source = frozen.get("entries") or state.get("glossary") or []
        human_actions = [item for item in state.get("human_actions") or []
                         if isinstance(item, dict)
                         and str(item.get("record_type") or "") == "human_decision"]

        merged = _project.merge_confirmed_knowledge(
            current,
            glossary=glossary_source,
            style_rules=state.get("confirmed_style_rules") or [],
            human_decisions=human_actions,
            concept_decisions=state.get("concept_decisions"),
            concept_languages=(state.get("source_lang"), state_target_lang(state)),
            source_job_id=job_id,
            source_job_name=str(state.get("filename") or ""),
            actor=actor,
            report=report,
        )
        # `save_project` re-enters the lock and refuses to resurrect a project
        # that was deleted while this promotion was being prepared.
        return save_project(merged)


def project_memory_view(project=None):
    """项目记忆摘要；TM 计数取自既有受控存储（项目文件不持有 TM）。"""
    project = project if project is not None else system_project_view()
    view = _project.memory_view(project,
                                translation_memory_count=len(
                                    _c.load_tm(project["project_id"])))
    if not view["is_system"]:
        direction = project_direction(project)
        view.update(source_lang=direction["source_lang"],
                    target_lang=direction["target_lang"],
                    direction_inferred=direction["inferred"])
    return view


def project_summary(project):
    """项目页卡片需要的派生数据：记忆摘要 + 任务数（不落任何文件）。"""
    view = project_memory_view(project)
    jobs = list_project_jobs(project["project_id"])
    view["job_count"] = len(jobs)
    view["jobs"] = jobs
    return view


def _project_backup_dir():
    return _project.projects_root(_c.OUTPUT_DIR) / "_deleted"


# Deleting a project may have to erase tasks whose worker is still running.  The
# worker writes job state and committed pairs into that directory, so removing it
# underneath the worker loses everything it committed and makes its next write
# fail; the engine must be told to stop first, and the caller must not proceed
# while it is still winding down.
#
# The wait is deliberately short and bounded.  Cancellation is cooperative: a
# paused worker polls every 0.25 s and a running one checks between batches, so
# a task that can stop at all stops well inside this budget (the exit path
# measures 0.5–0.6 s end to end).  A worker blocked inside a provider call
# cannot be interrupted by any wait, so waiting longer only freezes the window —
# exactly what the non-blocking UI work exists to prevent.  On timeout the delete
# is refused with a reason instead of racing the writer.
#
# The budget covers the **whole** stop, asking included (M-1).  It used to start
# after the cancel request, and the request is itself a cross-process write:
# it merges into ``runtime_state.json`` under ``.runtime-write.lock`` with a
# *blocking* acquire, which on Windows is ``msvcrt.locking(LK_LOCK)`` — retries
# in whole seconds, ten of them.  A Windows Full Regression therefore saw a
# 3 s delete take 7.063 s, of which 4.06 s was the request and 3.0 s the wait:
# the constant bounded a wait nobody was actually waiting for yet.
DELETE_CANCEL_SETTLE_SECONDS = 3.0
DELETE_CANCEL_POLL_SECONDS = 0.05

#: How much of the budget the cancel request itself may occupy.
#:
#: The request is a *notification*, not a precondition: it is safe for it to
#: land late, because the caller refuses the delete whenever the task is still
#: running.  Past this cap it keeps going on a helper thread and the rest of the
#: budget goes to watching for the stop — the engine often sees the request
#: during that window anyway, since it reads ``cancel_requested`` between
#: batches.  Whatever happens, the caller never waits on another process's
#: state write for longer than this.
DELETE_CANCEL_REQUEST_SECONDS = 0.5

# Wall-clock split of the last bounded stop, written by
# :func:`_stop_jobs_for_delete` and read by :func:`delete_stop_stats`.
#
# M-1 needed this: a Windows Full Regression reported the delete taking 7.06 s
# against a 3 s budget, and the single total could not say *which* step
# overspent.  The suspicion was the settle loop; the loop is capped by
# construction (``deadline``), so the missing time had to be the cancel request
# itself — a cross-process ``runtime_state`` write.  Keeping the split here lets
# a failing assertion (or a CI log) name the step instead of guessing.  The
# shape mirrors ``core._RUNTIME_PERSIST_STATS``: one dict, updated in place.
def _new_delete_stop_stats():
    """A fresh timing split; these keys are the contract tests read."""
    return {
        "budget_seconds": DELETE_CANCEL_SETTLE_SECONDS,
        "cancel_seconds": 0.0,
        "settle_seconds": 0.0,
        "probe_seconds": 0.0,
        "probes": 0,
        "deadline_hit": False,
        "still_running": [],
        "cancel_pending": False,
        # E-6u: why a cancel request itself could not be written ("" = none).
        "cancel_error": "",
    }


#: The split of the most recent bounded stop.
_DELETE_STOP_STATS = _new_delete_stop_stats()

#: Cancel requests still in flight (see :data:`DELETE_CANCEL_REQUEST_SECONDS`).
#: Track which task directories each live request could still write to.
_DELETE_CANCEL_THREADS: dict[threading.Thread, frozenset[str]] = {}
_DELETE_CANCEL_THREADS_LOCK = threading.Lock()


def _pending_delete_cancels(job_ids=None):
    """Whether a cancel request for these tasks has not finished writing yet.

    A request still in flight is the one state the caller must not ignore: it
    cannot prove the engine was asked to stop, and a *late* ``runtime_state``
    write must never land after the task directory is gone — that would
    re-create the task as a half-written directory, the exact resurrection race
    ``delete_project`` guards against.
    """
    with _DELETE_CANCEL_THREADS_LOCK:
        for thread in list(_DELETE_CANCEL_THREADS):
            if not thread.is_alive():
                del _DELETE_CANCEL_THREADS[thread]
        return any(job_ids is None or not pending.isdisjoint(job_ids)
                   for pending in _DELETE_CANCEL_THREADS.values())


def _deliver_cancel(job_ids, deadline):
    """Ask running tasks to stop, waiting for delivery only until ``deadline``.

    ``core.request_job_cancel`` is a state write under the bounded
    ``.runtime-write.lock`` (E-6t: two seconds, then ``JobLockTimeout``).  A
    foreign writer can therefore make the request *fail* instead of waiting;
    E-6u treats the entry as a GUI action, so the failure travels back to the
    interface — but this helper delivers it on a thread so the caller's wait
    stays finite.  The failures are returned instead of swallowed: the delete
    message must not claim "cancel requested" when nothing was written.
    """
    failures = []

    def send():
        for job_id in job_ids:
            try:
                _c.request_job_cancel(job_id, force=True)
            except _job_lock.JobLockTimeout as exc:
                # Retriable conflict, exactly as ``job_lock`` documents: report
                # it so the user is told to retry instead of watching a task
                # that never received the request disappear.
                failures.append(str(exc))
            except Exception:  # noqa: BLE001 - continue delivery to the remaining tasks
                failures.append("任务状态写入失败。")

    worker = threading.Thread(target=send, name="folith-delete-cancel",
                              daemon=True)
    with _DELETE_CANCEL_THREADS_LOCK:
        worker.start()
        _DELETE_CANCEL_THREADS[worker] = frozenset(job_ids)
    worker.join(max(0.0, deadline - time.monotonic()))
    return failures


def delete_stop_stats():
    """The timing split of the most recent bounded stop (see the dict above)."""
    stats = dict(_DELETE_STOP_STATS)
    stats["cancel_pending"] = _pending_delete_cancels()
    return stats


def _job_still_running(job_id):
    """Whether this task's directory must not be removed right now.

    ``is_job_worker_alive`` only sees threads of *this* process, so it is false
    in engine (subprocess) mode even while the engine is translating at full
    speed.  The authoritative, cross-process entries are the OS worker lock plus
    the durable runtime status (``job_is_active``) and the core's own
    ``_job_execution_alive`` — the same probe the GUI reaches through
    ``read_models.job_has_live_worker`` (a local thread, a supervised child that
    has not published a status yet, or a recorded owner pid).
    """
    try:
        return bool(_c.job_is_active(job_id)) or bool(_c._job_execution_alive(job_id))
    except Exception:  # noqa: BLE001 - unreadable liveness must never authorise deletion
        return True


def stop_job_for_delete(job_id):
    """Cancel one task and wait (bounded) until its directory is safe to remove.

    This is the single-task entry for ``adapter.delete_job`` (the GUI's main
    delete path) and it reuses the *same* policy as the project cascade:
    :func:`_job_still_running` for liveness and
    :data:`DELETE_CANCEL_SETTLE_SECONDS` for the bounded settle.  There is no
    second liveness vocabulary to drift.

    The cancel is only issued for a task that is running.  An idle task keeps
    today's behaviour: no extra state write, no wait, the directory is removed
    immediately.  A task that is still running at the deadline stays in place —
    the caller must not delete it (the return value is False).
    """
    still_running = _stop_jobs_for_delete([job_id])
    conflict = _DELETE_STOP_STATS.get("cancel_error")
    if still_running and conflict:
        # The request itself never reached the task (or is still stuck waiting
        # for the bounded lock): this is a retriable conflict, not "the task
        # ignored the cancel".  Raise the user-readable message so the GUI can
        # tell the user to retry instead of deleting a task on a false premise
        # (E-6u).
        raise ValueError(
            f"删除前无法写入取消请求：{conflict}"
            "本次没有删除这个任务，请稍后重试。")
    return not still_running


def _stop_jobs_for_delete(job_ids):
    """Cancel tasks with live execution evidence and wait for them to stop.

    One deadline covers both delivery and settling. An idle or finished task
    needs no runtime write, while a pending cancel for a target still prevents
    removal until its writer returns.
    """
    deadline = time.monotonic() + DELETE_CANCEL_SETTLE_SECONDS
    stats = _new_delete_stop_stats()

    def probe(job_id):
        began = time.monotonic()
        try:
            return _job_still_running(job_id)
        finally:
            stats["probe_seconds"] += time.monotonic() - began
            stats["probes"] += 1

    running = [job_id for job_id in job_ids if probe(job_id)]
    cancel_failures = []
    if running:
        began = time.monotonic()
        cancel_failures = _deliver_cancel(
            running, min(deadline, began + DELETE_CANCEL_REQUEST_SECONDS))
        stats["cancel_seconds"] = time.monotonic() - began

    settle_began = time.monotonic()
    if running:
        running = [job_id for job_id in job_ids if probe(job_id)]
    while running and time.monotonic() < deadline:
        time.sleep(min(DELETE_CANCEL_POLL_SECONDS,
                       max(0.0, deadline - time.monotonic())))
        running = [job_id for job_id in running if probe(job_id)]
    stats["settle_seconds"] = time.monotonic() - settle_began
    stats["deadline_hit"] = bool(running)

    # The writer may fail after the short delivery wait, during settling.
    pending = _pending_delete_cancels(job_ids)
    if cancel_failures:
        stats["cancel_error"] = cancel_failures[0]
    if pending:
        # The request is still writing.  Two things follow, and both say "do not
        # remove the directory": we cannot prove the engine was ever asked to
        # stop, and a late ``runtime_state`` write would re-create the directory
        # we just removed.  Report it as still running — the caller refuses, so
        # the task (and the write) stay consistent.
        if not running:
            running = list(job_ids)
        if not stats["cancel_error"]:
            # E-6u: with the bounded lock the request can also be stuck behind a
            # foreign writer.  Say so, so the refusal is actionable ("retry
            # later") instead of reading as "the task ignored the cancel".
            stats["cancel_error"] = "取消请求尚未写完，可能仍在等待状态锁（锁等待上限 2 秒）；"

    stats["still_running"] = list(running)
    _DELETE_STOP_STATS.update(stats)
    return running


@_serialized_project_mutation
def delete_project(project_id, *, confirm_name, move_jobs_to=None, cascade=False):
    """删除项目（永久，不可逆），删除前先写可恢复备份。

    四重保护，缺一不可：

    1. 系统工作区「未分类」永远不可删除：它是所有无归属任务的容器；
    2. 必须逐字输入项目名称确认（`confirm_name`），避免误点；
    3. 项目下仍有任务时默认**拒绝删除**，提示先移动或删除任务。若显式指定
       `cascade=True`，则确认承担风险同时删除该项目下所有任务；
       可选参数 `move_jobs_to` 保留给程序化调用（先批量移走再删）；
    4. 删除前把完整项目记忆（含已审校译对）写入
       `outputs/projects/_deleted/<id>-<时间>.json`。

    级联删除的第 5 条（`cascade=True` 时）：**先取消、再有界等待**，任务真的
    停下才删目录。正在跑的引擎如果收到删除而不收到取消，会边写边被删——它已
    提交的批次随目录一起消失，下一次写入还会把任务目录"复活"成半写状态。等到
    `DELETE_CANCEL_SETTLE_SECONDS` 仍未停下时，本次删除整体失败且**不删任何
    任务**（不会出现删了一半的项目），用户可稍后重试。

    备份就是 `import_project_memory` 能直接吃回去的格式，因此误删在实践中
    仍然可恢复。
    """
    if _project.is_system_project_id(project_id):
        raise ValueError(
            f"「{_project.SYSTEM_PROJECT_NAME}」是系统工作区，不能删除")
    project = load_project(project_id)
    if project is None:
        raise ValueError(f"项目不存在：{project_id}")

    label = str(confirm_name or "").strip()
    if label != project["name"]:
        raise ValueError(f"确认名称不匹配：请输入项目名称「{project['name']}」")

    jobs = list_project_jobs(project["project_id"])
    reassigned: list[str] = []
    deleted_jobs: list[str] = []
    if jobs:
        if cascade:
            job_ids = [job["job_id"] for job in jobs]
            still_running = _stop_jobs_for_delete(job_ids)
            if still_running:
                names = "、".join(
                    str((job["state"] or {}).get("filename") or job["job_id"])
                    for job in jobs if job["job_id"] in still_running)
                reason = _DELETE_STOP_STATS.get("cancel_error")
                raise ValueError(
                    f"有 {len(still_running)} 个任务仍在运行（{names}）；"
                    + (reason if reason else "已请求取消，但它们在限定时间内没有停下。")
                    + "本次没有删除任何任务或项目，请稍后重试。")
            for jid in job_ids:
                _c.delete_job(jid, allow_active=True)
                deleted_jobs.append(jid)
        elif move_jobs_to is None:
            raise ValueError(
                f"项目下仍有 {len(jobs)} 个任务，请先移动或删除这些任务，再删除项目")
        else:
            target = resolve_project_ref(move_jobs_to, create=False)
            result = assign_jobs_to_project([job["job_id"] for job in jobs],
                                            target["project_id"])
            reassigned = result["moved"]
            if result["skipped"]:
                reasons = "；".join(f"{item['job_id']}：{item['reason']}"
                                   for item in result["skipped"])
                raise ValueError(f"有任务无法移出，已取消删除：{reasons}")

    backup_dir = _project_backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = backup_dir / f"{project['project_id']}-{stamp}.json"
    backup.write_text(export_project_memory(project["project_id"]),
                      encoding="utf-8")

    shutil.rmtree(_project.project_dir(_c.OUTPUT_DIR, project["project_id"]),
                  ignore_errors=True)
    return {"project_id": project["project_id"], "name": project["name"],
            "backup": backup, "reassigned_jobs": reassigned,
            "deleted_jobs": deleted_jobs}


def list_project_conflicts(project_id):
    """项目的待决冲突（导入时发现、等待人工决定）。"""
    project = load_project(project_id)
    if project is None:
        return []
    return _project.pending_conflicts(project)


@_serialized_project_mutation
def resolve_project_conflict(project_id, conflict_id, *, adopt_incoming=True,
                             actor="用户"):
    """处理一条待决冲突：采纳导入版本，或保留本地版本。

    两种选择都会被记入项目 `promotion_log`，因此"为什么是这个译名"可追溯。
    翻译记忆的改动在这里写入，因为 TM 存储不归项目文件所有。
    """
    project = require_project(project_id)
    conflict = next((item for item in _project.pending_conflicts(project)
                     if item.get("conflict_id") == conflict_id), None)
    if conflict is None:
        raise ValueError("冲突不存在或已处理")
    updated, tm_change = _project.resolve_conflict(
        project, conflict, adopt_incoming=adopt_incoming, actor=actor)
    saved = save_project(updated)
    if tm_change:
        target_tm = _c.load_tm(saved["project_id"])
        for key, record in tm_change.items():
            # 冲突记录里的 source 就是记忆**键**，因此作用域（目标语言）随之保留；
            # 记录字段缺失时从键前缀补上，让"这条记忆属于哪种语言"不依赖键格式。
            language, _ = _c.tm_unscope_key(key)
            if language and not record.get("target_lang"):
                record["target_lang"] = language
            target_tm[key] = record
        _c.save_tm(target_tm, saved["project_id"])
    return saved


def resolve_all_project_conflicts(project_id, *, adopt_incoming=False, actor="用户"):
    """批量处理全部待决冲突；返回处理条数。

    默认**保留本地**：批量操作最容易误伤，默认值必须是保守的那一边。
    """
    handled = 0
    for conflict in list(list_project_conflicts(project_id)):
        resolve_project_conflict(project_id, conflict["conflict_id"],
                                 adopt_incoming=adopt_incoming, actor=actor)
        handled += 1
    return handled


def export_project_memory(project_id):
    """导出项目记忆为可移植 JSON 文本（含该项目自己的已审校记忆）。

    `project_id` 可以是历史别名 `default`——它归一到系统工作区，因此旧链接
    与旧脚本不会撞上"项目不存在：default"。
    """
    project = require_project(project_id)
    payload = _project.export_memory(
        project, translation_memory=_c.load_tm(project["project_id"]))
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def import_project_memory(raw, *, name=None, description="", dry_run=False):
    """导入项目记忆（只增不改），返回 (项目, 报告)。

    同名项目会被**并入**，而不是新建重复项目；`name` 可以显式改名。名称没命中
    时新建一个 UUID 项目（ID 现场生成，不再由名称派生）。
    翻译记忆由本层合并，因为 TM 存储不归项目文件所有。
    `dry_run` 只返回会发生什么（翻译记忆只给传入条数），不写任何文件。
    """
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > _project.MAX_IMPORT_BYTES:
            raise ValueError("项目记忆文件过大，已拒绝导入")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError("项目记忆文件必须是 UTF-8 编码的 JSON") from exc
        except ValueError as exc:
            raise ValueError(f"项目记忆文件不是合法 JSON：{exc}") from exc
    elif isinstance(raw, str):
        if len(raw.encode("utf-8")) > _project.MAX_IMPORT_BYTES:
            raise ValueError("项目记忆文件过大，已拒绝导入")
        payload = json.loads(raw)
    elif isinstance(raw, dict):
        payload = raw
    else:
        raise ValueError("无法识别的项目记忆输入")

    payload = _project.validate_memory_payload(payload)
    source_name = str(name or (payload.get("project") or {}).get("name") or "").strip()
    if dry_run:
        existing = find_project_by_name(source_name) if source_name else None
        project_id = ((existing or {}).get("project_id")
                      or _project.new_project_id())
        project, report, _tm = _project.import_memory(
            existing, payload, name=name, project_id=project_id,
            description=description)
        return project, report

    # 锁顺序固定：创建锁（create.project.lock）→ 项目锁 → 记忆写锁，与 create_project 一致。
    def _import_into(project_id, *, creating):
        with project_mutation_lock(project_id):
            current = None
            if not creating:
                current = load_project(project_id)
                if current is None:
                    raise ValueError("项目已被删除，本次导入未生效。")
            project, report, imported_tm = _project.import_memory(
                current, payload, name=name, project_id=project_id,
                description=description)
            saved = (_create_project_record(project) if creating
                     else save_project(project))
            # 译对合并和冲突登记留在同一次项目锁里（顺序固定：项目锁 → 记忆写锁），
            # 中途别处的改动要么排在前面被读到，要么排在后面，不会被旧记录盖掉。
            if imported_tm:
                saved = _import_translation_memory(
                    saved, imported_tm, report,
                    imported_from=str((payload.get("project") or {}).get("name") or ""))
        return saved, report

    existing = find_project_by_name(source_name) if source_name else None
    if existing is not None:
        return _import_into(existing["project_id"], creating=False)

    create_lock = _store_lock.project_lock_path(
        _project.projects_root(_c.OUTPUT_DIR), "create")
    with _store_lock.mutation_lock(create_lock, purpose="项目列表"):
        existing = find_project_by_name(source_name) if source_name else None
        if existing is None:
            return _import_into(_project.new_project_id(), creating=True)
        existing_id = existing["project_id"]
    return _import_into(existing_id, creating=False)


def _import_translation_memory(saved, imported_tm, report, *, imported_from):
    """把导入的译对并进项目记忆（只增不改），本地不同的登记为待决冲突。

    读盘、比较和写入都在记忆自己的写锁里完成；读盘失败时抛错，什么都不写。
    """
    entries = {}
    for key, record in imported_tm.items():
        language = _tm_scope.tm_record_language(key, record)
        if language:
            # 语言可证明：经 tm_put 写入，保证键与记录字段都是规范形态
            # （只靠键前缀传语言，任何一次键重写都会静默丢掉语言身份）。
            _c.tm_put(entries, _tm_scope.tm_unscope_key(key)[1],
                      record["target"], language)
        else:
            # 语言不可证明：条目保留，但永不参与自动命中（fail closed）。
            entries[key] = record
    result = _tm_persistence.save_tm_add_only(entries, saved["project_id"])
    report["tm_added"] = result["added"]
    report["tm_conflicts_count"] = result["conflicts"]
    local = {item["key"]: {"target": item["local"]}
             for item in result["entries"] if item["action"] == "conflict"}
    recorded = _project.record_tm_conflicts(
        saved, local, entries, imported_from=imported_from)
    if recorded:
        report["conflicts_recorded"] = report.get("conflicts_recorded", 0) + recorded
        saved = save_project(saved)
    return saved


def _empty_injection():
    return {"glossary": [], "style_rules": "", "glossary_version": None,
            "glossary_hash": ""}


def _injection_allowed(project, target_lang, source_lang):
    """项目记忆能否注入这个任务：未分类永不注入；方向对不上也不注入。

    项目有方向、而任务的目标语言说不清时同样不注入——译名属于目标语言，
    证明不了就不复用（和翻译记忆的作用域规则一致）。项目没有方向（旧项目、
    推断不出）时保持原行为。
    """
    if _project.is_system_project(project):
        return False
    direction = project_direction(project)
    if not direction["target_lang"]:
        return True
    return _project.directions_compatible(
        direction["source_lang"], direction["target_lang"],
        source_lang, target_lang)


def project_injection(project_id, target_lang=None, source_lang=None):
    """新任务启动时注入的项目记忆（锁定术语 + 确认风格规则）。

    「未分类」不注入：它只汇总各任务自己的术语，不向新任务提供任何东西。
    方向（目标语言）与项目不同的任务也不注入。
    """
    if not str(project_id or "").strip():
        return _empty_injection()
    project = load_project(project_id)
    if project is None or not _injection_allowed(project, target_lang, source_lang):
        return _empty_injection()
    return _with_learned_style(_project.injection_for(project), project)


def _with_learned_style(injection, project):
    from folith.engine import learned_style
    from folith.style_profile import merge_user_style_rules
    learned = learned_style.injection_text(project)
    if learned:
        injection["style_rules"] = merge_user_style_rules(injection["style_rules"], learned)
    return injection


def _project_now_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _project_memory_injection(state, target_lang=None):
    """读取任务所属项目的记忆，供管线注入。

    返回 (glossary_entries, style_text, meta)；任务属于「未分类」、项目不存在、
    语言方向对不上或记忆为空时返回空值，因此对没有项目的任务完全无副作用。
    `target_lang` 是这次运行的目标语言（任务记录里可能还没写入）。
    """
    try:
        project_id = resolved_project_id(state)
        if not project_id:
            return [], "", {}
        project = load_project(project_id)
        if project is None:
            return [], "", {}
        if not _injection_allowed(project, target_lang or (state or {}).get("target_lang"),
                                  (state or {}).get("source_lang")):
            return [], "", {}
        injection = _with_learned_style(_project.injection_for(project), project)
    except Exception:  # 项目记忆损坏不应阻断翻译
        return [], "", {}
    meta = {
        "project_id": project_id,
        "glossary_version": injection.get("glossary_version"),
        "glossary_hash": injection.get("glossary_hash") or "",
        "style_guide": injection.get("style_guide") or {},
    }
    return injection["glossary"], injection["style_rules"], meta


# ================= 语言方向 =================


def _job_direction(state):
    """任务的语言方向（保存值原样）；说不清的一侧是空串。"""
    state = state or {}
    return (str(state.get("source_lang") or "").strip(),
            str(state.get("target_lang") or "").strip())


def project_direction(project, jobs=None):
    """项目的语言方向：已设定的优先，否则由项目里的任务推断。

    返回 {"source_lang", "target_lang", "inferred"}；设定和推断都没有时两个语言
    都是空串（调用方据此提示用户设置）。推断取项目里**最多任务使用**的方向，
    并列时取先出现的；只看目标语言已知的任务。

    ``jobs``：调用方已经拿到的本项目任务（``{"state": ...}``，精简摘要即可，
    只读 ``source_lang`` / ``target_lang``）。省略时读按签名缓存的任务摘要
    （``project_digest``）；不走 ``list_project_jobs``，因为后者会读出并复制
    **全部**任务的完整状态——逐个项目调用时是秒级、且占着 GIL 让界面卡住。
    摘要读不出来时才退回 ``list_project_jobs``。
    """
    project = _project.normalize_project(project)
    if _project.is_system_project(project):
        return {"source_lang": "", "target_lang": "", "inferred": False}
    if project["target_lang"]:
        return {"source_lang": project["source_lang"],
                "target_lang": project["target_lang"], "inferred": False}
    if jobs is None:
        from folith import project_digest
        jobs = project_digest.jobs_of(project_digest.grouped_by_project(_c),
                                      project["project_id"])
    if jobs is None:
        jobs = list_project_jobs(project["project_id"])
    counts, first = {}, {}
    for job in jobs:
        source, target = _job_direction(job.get("state"))
        key = _project.direction_key(source, target)
        if not key[1]:
            continue
        counts[key] = counts.get(key, 0) + 1
        first.setdefault(key, (source, target))
    if not counts:
        return {"source_lang": project["source_lang"], "target_lang": "",
                "inferred": False}
    best = max(counts, key=lambda key: counts[key])
    return {"source_lang": first[best][0], "target_lang": first[best][1],
            "inferred": True}


@_serialized_project_mutation
def set_project_direction(project_id, source_lang, target_lang):
    """设置项目的语言方向（人工动作）。已有术语 / 记忆不会被改写。"""
    project = require_project(project_id)
    if not str(target_lang or "").strip():
        raise ValueError("目标语言不能为空")
    return save_project(_project.set_direction(project, source_lang, target_lang))


# ================= 单条术语 =================


def _task_term_entry(state, source):
    key = str(source or "").strip().casefold()
    frozen = (state.get("glossary_frozen") or {}).get("entries") or []
    for pool in (state.get("glossary") or [], frozen):
        for entry in pool:
            if str(entry.get("source") or "").strip().casefold() == key \
                    and entry.get("status") == "locked":
                return entry
    return None


def promote_term_to_project(job_id, source, *, actor="user"):
    """只把任务里**这一条**已锁定术语提升进项目术语库。

    不带走风格规则、人工决定或任务里的其它术语。任务在「未分类」时拒绝：
    那里没有可写入的项目术语库。另一个任务已给出不同译名时，登记为待审核冲突，
    不覆盖。返回 (项目, 合并报告)。
    """
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    owner = project_for_job(job_id, state)
    if owner is None or _project.is_system_project(owner):
        raise ValueError("这个任务在「未分类」里；请先把它移入一个项目。")
    entry = _task_term_entry(state, source)
    if entry is None:
        raise ValueError(f"任务术语表里没有已锁定的「{source}」")
    report = {}
    with project_mutation_lock(owner["project_id"]):
        current = load_project(owner["project_id"]) or owner
        merged = _project.merge_confirmed_knowledge(
            current, glossary=[entry], source_job_id=job_id,
            source_job_name=str(state.get("filename") or ""), actor=actor,
            report=report)
        return save_project(merged), report


@_serialized_project_mutation
def set_project_term(project_id, source, target, *, domain="", note="",
                     forbidden=(), actor="用户"):
    """人工添加或编辑项目术语库里的一条术语（唯一允许就地改写译名的入口）。"""
    project = require_project(project_id)
    return save_project(_project.set_term(
        project, source, target, domain=domain, note=note, forbidden=forbidden,
        actor=actor))


@_serialized_project_mutation
def remove_project_term(project_id, source, *, actor="用户"):
    project = require_project(project_id)
    return save_project(_project.remove_term(project, source, actor=actor))


# ================= 移到项目：一个操作，先预览再执行 =================


def _task_terms(state):
    frozen = (state.get("glossary_frozen") or {}).get("entries")
    return list(frozen or state.get("glossary") or [])


def _move_tm_pairs(state):
    """任务里可以进翻译记忆的已审校译对：[(键, 原文, 译文, 语言)]。"""
    language = state_target_lang(state)
    pairs = []
    for pair in state.get("pairs") or []:
        source = str(pair.get("source") or "")
        target = str(pair.get("target") or "")
        if not pair.get("reviewed") or not _tm_eligible(source, target):
            continue
        key = _c.tm_scope_key(language, source)
        if key:
            pairs.append((key, source, target, language))
    return pairs


def suggest_project_for_direction(source_lang, target_lang, *, exclude=""):
    """方向相同的活动项目（第一个），没有则 None。"""
    for project in list_active_projects():
        if _project.is_system_project(project) or project["project_id"] == exclude:
            continue
        direction = project_direction(project)
        if direction["target_lang"] and _project.directions_compatible(
                direction["source_lang"], direction["target_lang"],
                source_lang, target_lang):
            return {"project_id": project["project_id"], "name": project["name"],
                    "source_lang": direction["source_lang"],
                    "target_lang": direction["target_lang"]}
    return None


def _move_run(job_ids, *, project_id=None, new_project=None, carry_terms=True,
              carry_tm=True, commit=False, actor="用户"):
    from contextlib import ExitStack, nullcontext

    job_ids = [str(job) for job in job_ids or [] if str(job or "").strip()]
    if not job_ids:
        raise ValueError("请先选择至少一个任务")
    created = False
    if new_project is not None:
        name = validate_project_name(new_project.get("name"))
        target = _project.empty_project(_project.new_project_id(), name)
        target["source_lang"] = str(new_project.get("source_lang") or "").strip()
        target["target_lang"] = str(new_project.get("target_lang") or "").strip()
        if not target["target_lang"]:
            first = _c.load_job_state(job_ids[0])
            if first is not None:
                target["source_lang"], target["target_lang"] = _job_direction(first)
        created = True
    else:
        target = require_project(project_id)
    to_system = _project.is_system_project(target)
    target_id = target["project_id"]

    reports, moved, skipped = [], [], []
    with ExitStack() as stack:
        persisted = not created
        if commit and not created and not to_system:
            stack.enter_context(project_mutation_lock(target_id))
            target = require_project(target_id)
        direction = ({"source_lang": "", "target_lang": "", "inferred": False}
                     if to_system else project_direction(target)
                     if not created else {
                         "source_lang": target["source_lang"],
                         "target_lang": target["target_lang"], "inferred": False})
        tm = {} if to_system or created else _c.load_tm(target_id)
        tm_dirty = False
        project_dirty = False
        adopted = False

        for job_id in job_ids:
            lock = job_state_mutation_lock(job_id) if commit else nullcontext()
            with lock:
                state = _c.load_job_state(job_id)
                report = {"job_id": job_id, "name": "", "status": "move",
                          "reason": "", "source_lang": "", "target_lang": "",
                          "terms_added": [], "terms_updated": [],
                          "terms_conflicting": [], "terms_same": 0,
                          "terms_provisional": 0, "tm_added": 0, "tm_skipped": 0,
                          "direction_mismatch": False, "suggested_project": None,
                          "carries_nothing": False}
                if state is None:
                    report.update(status="skip", reason="任务不存在")
                    reports.append(report)
                    skipped.append({"job_id": job_id, "reason": report["reason"]})
                    continue
                report["name"] = str(state.get("filename") or job_id)
                report["source_lang"], report["target_lang"] = _job_direction(state)
                if resolved_project_id(state) == target_id:
                    report.update(status="skip", reason="已在该项目中")
                elif _c.job_is_active(job_id, state):
                    report.update(status="skip", reason="任务正在运行，无法改归属")
                if report["status"] == "skip":
                    reports.append(report)
                    skipped.append({"job_id": job_id, "reason": report["reason"]})
                    continue

                entries = _task_terms(state)
                report["terms_provisional"] = sum(
                    1 for e in entries if e.get("status") not in ("locked", "rejected"))
                job_source, job_target = report["source_lang"], report["target_lang"]
                if to_system:
                    report["carries_nothing"] = True
                else:
                    if not direction["target_lang"] and job_target:
                        # 项目还没有方向：以第一个移入的任务为准
                        direction = {"source_lang": job_source,
                                     "target_lang": job_target, "inferred": False}
                        target = _project.set_direction(target, job_source, job_target)
                        project_dirty = adopted = True
                    compatible = _project.directions_compatible(
                        direction["source_lang"], direction["target_lang"],
                        job_source, job_target)
                    if not compatible:
                        report["direction_mismatch"] = True
                        report["carries_nothing"] = True
                        report["suggested_project"] = suggest_project_for_direction(
                            job_source, job_target, exclude=target_id)
                    else:
                        if carry_terms:
                            merge_report = {}
                            before = {e["source"].casefold(): e
                                      for e in target["glossary"]}
                            plan = _project.plan_term_merge(
                                target, entries, source_job_id=job_id)
                            target = _project.merge_confirmed_knowledge(
                                target, glossary=entries, source_job_id=job_id,
                                source_job_name=report["name"], actor=actor,
                                how=_project.ORIGIN_MOVE, report=merge_report)
                            report["terms_added"] = [
                                {"source": e["source"],
                                 "target": _project._term_target(e)}
                                for e in plan["added"]]
                            report["terms_updated"] = [
                                {"source": e["source"],
                                 "target": _project._term_target(e)}
                                for e in plan["updated"]]
                            report["terms_conflicting"] = [
                                {"source": c["source"], "task": c["incoming"],
                                 "project": c["local"]} for c in plan["conflicts"]]
                            report["terms_same"] = len(plan["same"])
                            project_dirty = project_dirty or any(
                                plan[k] for k in ("added", "updated", "conflicts"))
                        if carry_tm:
                            for key, source, text, language in _move_tm_pairs(state):
                                current = tm.get(key)
                                if current is None:
                                    _c.tm_put(tm, source, text, language)
                                    report["tm_added"] += 1
                                    tm_dirty = True
                                elif str(current.get("target") or "") != text:
                                    report["tm_skipped"] += 1
                reports.append(report)
                moved.append(job_id)
                if commit:
                    if created and not persisted:
                        target = _create_project_record(target)
                        persisted = True
                        project_dirty = False
                        stack.enter_context(project_mutation_lock(target_id))
                    if project_dirty and not to_system:
                        target = save_project(target)
                        project_dirty = False
                    if tm_dirty:
                        _c.save_tm(tm, target_id)
                        tm_dirty = False
                    state["project_id"] = target_id
                    _c.save_job_state(job_id, state)
    # 没有任何任务可移时 `persisted` 仍为 False：不会留下空项目。
    return {"project": target, "created": created and persisted if commit else created,
            "moved": moved, "skipped": skipped, "reports": reports,
            "direction": direction, "direction_adopted": adopted}


def preview_move_jobs(job_ids, *, project_id=None, new_project=None,
                      carry_terms=True, carry_tm=True):
    """干跑：不写任何东西，返回每个任务移过去之后会发生什么。

    每个任务一份 report：terms_added / terms_conflicting / terms_same /
    terms_provisional（留在任务里）、tm_added / tm_skipped、direction_mismatch
    与方向相同的 suggested_project。多个任务按顺序累计（后一个任务看得到前一个
    带来的术语）。
    """
    return _move_run(job_ids, project_id=project_id, new_project=new_project,
                     carry_terms=carry_terms, carry_tm=carry_tm, commit=False)


def move_jobs_to_project(job_ids, *, project_id=None, new_project=None,
                         carry_terms=True, carry_tm=True, actor="用户"):
    """把任务移入项目，并按规则带上术语与翻译记忆（唯一的移动入口）。

    - 已锁定术语进项目术语库；暂定术语留在任务里；
    - 翻译记忆只增不改；
    - 同原文不同译名 → 登记为「和术语库不一致」待审核，不覆盖；
    - 语言方向不同 → 任务照样移入，但不带术语和记忆；
    - 目标是「未分类」→ 什么都不带；来源项目的记忆保持原样；
    - `new_project={"name", "source_lang", "target_lang"}` = 先建项目（方向缺省
      取自第一个任务）再同样移动。
    """
    if _project.is_system_project_id(project_id or ""):
        ensure_system_project()
    return _move_run(job_ids, project_id=project_id, new_project=new_project,
                     carry_terms=carry_terms, carry_tm=carry_tm, commit=True,
                     actor=actor)
