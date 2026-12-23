"""分节批次调度：章节之间并行、章节之内顺序（#647）。

`translate_stage` 在 ``translation_concurrency > 1`` 时原本预提交
``concurrency * 2`` 个批次，谁先返回谁先算完，提交仍按批次序。这让同一章节里
相邻批次并发：第 N+1 批装配上下文时第 N 批还没提交，``recent_target_context``
拿不到刚刚产出的译文，``entity_registry`` / 临时提示也停在更早的提交点，于是
人称、语气与专名在同一场景里漂移（#630 的同源问题）。

这里的调度把「并行单位」从批次换成章节（``semantic_units`` / ``section_digests``
/ ``document_profile.sections`` 给出的连续段区间）：

* 同一章节的批次在同一个 lane 里**顺序**执行，第 N+1 批通过
  :class:`BatchPairContext` 看到第 N 批刚产出的译文；
* 不同章节分到不同 lane **并行**执行；lane 数 = ``min(章节数, 并发数)``，
  也就是每个 lane 同时只发一个请求，provider 看到的并发与配置一致；
* 提交与 journal 仍是全局批次序：消费者按索引等待并提交，``_commit_batch``
  依旧是唯一的写状态者。

**确定性**：一个批次的上下文 = 阶段开始时已提交的译文（冻结基线，按本节段区间
裁剪）+ 本章节之前批次刚产出的译文。它不看其它章节「此刻碰巧提交到哪」，也不
看崩溃恢复前别的章节提交了什么，所以同一份输入在任意线程时序、任意断点续跑下
生成同一份请求。跨章节的相邻译文因此不进入提示词——并行的代价写在这里，而不是
变成随机结果。

**回退**：章节不足两个（没有语义单元、整篇一个单元、或只有一批）时调用方继续
走原有的窗口预提交路径；单章节文档没有可并行的单位，硬拆只会破坏连续性。

**代价**：章节数不是并发数的整数倍时，最后一轮只有少量章节可跑，尾部并发上
不满（``ceil(S/C) * C / S`` 的额外耗时）。实测（合成文档、固定 mock 延迟）：
12 章 / 24 章与窗口预提交持平，6 章 / 并发 4 时 +20 %～+36 %，这是「章节内
顺序执行」换来的确定性，不是调度器额外开销。

**2026-12-12（#657 第一刀）**：lane 不再预分配，空闲 lane 从共享游标领下一章；
章节长度不齐（最长 ≥ 平均 1.5×）时在途窗口从 ``并发 × 3`` 放宽到 ``并发 × 6``。
请求内容不变（仍是「冻结基线 + 本章节前批译文」，章节间不互相看），只减少
「长章节占着 lane、短章节等提交游标」的空转：120 段、六章 10/7/5/4/3/2 批、
并发 4、每批 200 ms 的端到端中位从 3.47 s 降到 2.19 s（−37%）；均匀章节的
窗口保持 ``× 3``（同一基准 C4 0.609 → 0.601 s），不改变原来的取舍。
"""
from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple


#: 未产出的段落占位。``recent_target_context`` 只读不写，共享一个空字典即可。
_EMPTY_PAIR: Dict[str, Any] = {}

#: ``plan_section_groups`` 的「还没有分组」哨兵（``None`` 是合法分组键）。
_UNSET = object()

#: 默认窗口 = ``concurrency * 3`` 个在途批次。旧实现是 ``concurrency * 2``，
#: 上一轮调到 ``* 3``（12 章 / 并发 4：窗口 8 → 3.2 s，窗口 12 → 2.85 s）。
#: 在途 bundle 只是内存里的批次结果，不影响落盘顺序或崩溃窗口。
_WINDOW_PER_CONCURRENCY = 3

#: 章节长度不齐时的窗口 = ``concurrency * 6``（#657）。2026-12-12 实测
#: （120 段、六章 10/7/5/4/3/2 批、并发 4、每批 200 ms）：``* 3`` 时最长章节要
#: 顺序跑 10 批，窗口先被前面的在途 bundle 占满，靠后的短章节只能等提交腾位，
#: 尾部一两个 lane 在跑 → 3.47 s；``* 6`` 让短章节提前装配、提交时直接使用 →
#: 2.21 s（−36%）。继续放宽到 ``* 9`` 无进一步收益（2.18–2.23 s）。均匀章节仍
#: 用 ``* 3``：同样的六章/并发 4，``* 6`` 的 C4 只从 0.605 s 变成 0.633 s，
#: 属于噪声级差异，但没有理由为它多压内存。
_WINDOW_PER_CONCURRENCY_UNEVEN = 6

#: 最长章节超过平均章节的这个倍数就算「长度不齐」，启用宽窗口。
_WINDOW_UNEVEN_RATIO = 1.5

#: 条件变量轮询间隔：取消/失败要能及时传到正在等窗口的 lane。
_POLL_SECONDS = 0.05


@dataclass(frozen=True)
class SectionGroup:
    """一个章节（或一段未覆盖的连续批次）在批次计划里的位置。

    ``start_segment`` / ``end_segment`` 是章节**完整**的段区间，不是本组批次
    覆盖到的部分：从断点续跑时本组只含剩下的批次，但上下文基线仍要按整节裁剪。
    未覆盖的连续批次（没有章节信息）保留 ``None``，由调用方按本组批次范围处理。
    """

    key: Any
    batch_indexes: Tuple[int, ...]
    start_segment: Optional[int] = None
    end_segment: Optional[int] = None

    def __len__(self) -> int:  # pragma: no cover - trivial
        return len(self.batch_indexes)


class BatchPairContext(Sequence):
    """按**段落下标**对齐的只读译文视图：已提交基线 + 本章节刚产出的译文。

    ``recent_target_context`` 只做 ``len(pairs)`` 与 ``pairs[index]``，所以这里
    不需要把整篇段落复制成新列表（旧实现每批 ``list(pairs)`` 是 O(n)，整篇
    O(n²)）。缺失的下标返回空字典：那一段属于并行中的其它章节，或尚未产出，
    与「还没有译文」在语义上一致。
    """

    __slots__ = ("_committed", "_staged", "_length", "_start", "_end")

    def __init__(self, committed: Sequence[Mapping[str, Any]],
                 staged: Optional[Mapping[int, Mapping[str, Any]]] = None,
                 length: int = 0,
                 start: int = 0,
                 end: Optional[int] = None):
        self._committed = committed
        self._staged = staged or {}
        self._length = max(0, int(length or 0))
        # 章节区间：区间外的已提交译文不进入上下文。并行章节之间没有先后关系，
        # 只有本章节自己产出的译文才是「前文」——这样同一份输入在全新运行、
        # 崩溃恢复和不同线程时序下拿到的请求完全一致。
        self._start = max(0, int(start or 0))
        self._end = self._length - 1 if end is None else min(int(end), self._length - 1)

    def __len__(self) -> int:
        return self._length

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(self._length))]
        position = int(index)
        if position < 0:
            position += self._length
        if not 0 <= position < self._length:
            raise IndexError(position)
        if position < self._start or position > self._end:
            return _EMPTY_PAIR
        pair = self._staged.get(position)
        if pair is not None:
            return pair
        if position < len(self._committed):
            return self._committed[position]
        return _EMPTY_PAIR

    def staged_indexes(self) -> Tuple[int, ...]:
        """本章节产出的段落下标（升序）；证据与测试用。"""
        return tuple(sorted(self._staged))


def _section_ranges(sections: Optional[Iterable[Any]]) -> List[Tuple[int, int, str]]:
    """把 section/unit 列表规整成 ``(start, end, key)``，忽略损坏条目。"""
    ranges: List[Tuple[int, int, str]] = []
    for position, section in enumerate(sections or ()):
        if not isinstance(section, Mapping):
            continue
        try:
            start = int(section.get("start_segment"))
            end = int(section.get("end_segment"))
        except (TypeError, ValueError):
            continue
        if start < 0 or end < start:
            continue
        key = str(section.get("unit_id") or section.get("section_id")
                  or section.get("source_range_id") or f"section-{position}")
        ranges.append((start, end, key))
    ranges.sort(key=lambda item: (item[0], item[1], item[2]))
    return ranges


def _batch_section_key(offset: int, size: int,
                       ranges: Sequence[Tuple[int, int, str]]
                       ) -> Optional[Tuple[int, int, str]]:
    """批次所属章节：优先完整包含，其次按起点落点。跨边界批次归前一节。"""
    end = offset + max(0, size) - 1
    for candidate in ranges:
        if candidate[0] <= offset and end <= candidate[1]:
            return candidate
    for candidate in ranges:
        if candidate[0] <= offset <= candidate[1]:
            return candidate
    return None


def _make_group(key: Any, indexes: Sequence[int],
                span: Optional[Tuple[int, int]]) -> SectionGroup:
    start, end = span if span is not None else (None, None)
    return SectionGroup(key, tuple(indexes), start, end)


def plan_section_groups(batches: Sequence[Sequence[Any]],
                        sections: Optional[Iterable[Any]],
                        *, start_batch: int = 0) -> List[SectionGroup]:
    """把批次计划切成连续的章节分组（按批次下标升序、互不重叠）。

    ``batches`` 是 ``translate_stage`` 已经算好的批次（每批若干段）。没有可用
    章节信息时返回**一个**分组——调用方据此回退到窗口预提交。
    """
    offsets: List[int] = []
    running = 0
    for batch in batches:
        offsets.append(running)
        running += len(batch)
    ranges = _section_ranges(sections)
    groups: List[SectionGroup] = []
    current_key: Any = _UNSET
    current: List[int] = []
    current_range: Optional[Tuple[int, int]] = None
    for bi in range(max(0, int(start_batch or 0)), len(batches)):
        match = _batch_section_key(offsets[bi], len(batches[bi]), ranges)
        key = match[2] if match is not None else None
        if current and key == current_key:
            current.append(bi)
            continue
        if current:
            groups.append(_make_group(current_key, current, current_range))
        current = [bi]
        current_key = key
        current_range = (match[0], match[1]) if match is not None else None
    if current:
        groups.append(_make_group(current_key, current, current_range))
    return groups


class SectionBatchPipeline:
    """章节并行、章节内顺序的批次流水线（提交由消费者按全局批次序完成）。

    调用方提供三个回调：

    * ``prepare(bi, context)`` 在 lane 线程里产出该批次的 bundle；``context``
      是 ``pair_context`` 的返回值（未提供时为 ``None``）；
    * ``commit(bundle)`` 在消费者线程里按批次序调用，负责真正的状态提交；
    * ``pair_context(bi, staged, group)`` 可选，``staged`` 是
      ``[(批次下标, 该批译文对列表), ...]``（本章节、本批次之前、按序），
      ``group`` 是该批次所属的章节分组（区间用于裁剪跨章节上下文）。

    ``window`` 是在途批次上限（默认 ``concurrency * 3``）。持有下一个待提交
    批次的 lane 永远可以越过窗口，所以等待不会互相锁死。
    """

    def __init__(self, groups: Sequence[SectionGroup], *,
                 prepare: Callable[[int, Any], Any],
                 commit: Callable[[Any], None],
                 concurrency: int = 1,
                 window: Optional[int] = None,
                 pair_context: Optional[Callable[
                     [int, List[Tuple[int, List[Mapping[str, Any]]]], SectionGroup], Any]] = None,
                 pause_check: Optional[Callable[[], None]] = None,
                 cancel_check: Optional[Callable[[], bool]] = None,
                 cancel_message: str = "任务已请求取消"):
        self._groups = [group for group in groups if len(group.batch_indexes)]
        self._prepare = prepare
        self._commit = commit
        self._concurrency = max(1, int(concurrency or 1))
        self._window = (max(1, int(window)) if window is not None
                        else self._default_window())
        self._pair_context = pair_context
        self._pause_check = pause_check
        self._cancel_check = cancel_check
        self._cancel_message = str(cancel_message or "cancelled")
        self._cond = threading.Condition()
        self._pending: Dict[int, Any] = {}
        self._errors: Dict[int, BaseException] = {}
        self._cancelled = threading.Event()
        self._next_commit = 0
        self._in_flight = 0
        self._max_in_flight = 0
        self._active_lanes = 0
        #: 共享章节游标：空闲 lane 直接领下一章，而不是等预先分给它的章节。
        #: 章节长度不齐时，轮转分派会让一个 lane 压着大半工作量、其它 lane
        #: 早早收工（2026-12-12：10/7/5/4/3/2 批、并发 4 → lane 负载 13/9/5/4）。
        self._group_cursor = 0
        self._cap_error: Optional[BaseException] = None

    # -- public -----------------------------------------------------------
    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        """从外部（例如消费者发现取消）中止所有 lane。"""
        self._cancelled.set()
        with self._cond:
            self._cond.notify_all()

    def run(self) -> Dict[str, Any]:
        """跑完整条流水线；任何批次的异常按批次序抛给调用方。"""
        indexes = [bi for group in self._groups for bi in group.batch_indexes]
        if not indexes:
            return self.stats()
        start, stop = min(indexes), max(indexes) + 1
        self._next_commit = start
        lane_count = self._lane_count()
        threads = [
            threading.Thread(target=self._run_lane,
                             name=f"ft-section-{number + 1}", daemon=True)
            for number in range(lane_count)
        ]
        with self._cond:
            self._active_lanes = len(threads)
        for thread in threads:
            thread.start()
        cap_error: Optional[BaseException] = None
        try:
            for bi in range(start, stop):
                try:
                    bundle = self._await_bundle(bi)
                except BaseException as exc:
                    from folith import usage_caps
                    if not usage_caps.is_cap_stop(exc):
                        raise
                    cap_error = exc
                    break
                self._commit(bundle)
                with self._cond:
                    self._next_commit = bi + 1
                    self._in_flight -= 1
                    self._cond.notify_all()
                if isinstance(bundle, dict) and bundle.get("usage_cap_stop"):
                    from folith import usage_caps
                    if cap_error is None:
                        cap_error = usage_caps.cap_error(bundle.get("usage_cap_message"))
        finally:
            self.cancel()
            for thread in threads:
                thread.join()
        if cap_error is not None:
            raise cap_error
        return self.stats()

    def stats(self) -> Dict[str, Any]:
        return {
            "mode": "section_pipeline",
            "sections": len(self._groups),
            "lanes": self._lane_count() if self._groups else 0,
            "batches": sum(len(group.batch_indexes) for group in self._groups),
            "window": self._window,
            "concurrency": self._concurrency,
            "max_in_flight": self._max_in_flight,
        }

    # -- scheduling -------------------------------------------------------
    def _default_window(self) -> int:
        """在途批次上限：均匀章节 ``* 3``，长度不齐 ``* 6``（#657）。"""
        base = self._concurrency * _WINDOW_PER_CONCURRENCY
        sizes = [len(group.batch_indexes) for group in self._groups]
        if sizes and max(sizes) >= _WINDOW_UNEVEN_RATIO * (sum(sizes) / len(sizes)):
            base = self._concurrency * _WINDOW_PER_CONCURRENCY_UNEVEN
        return max(1, base)

    def _lane_count(self) -> int:
        """lane 数 = min(章节数, 并发数)。

        lane 多于并发数会让「靠近提交游标的 lane」和其它 lane 抢并发额度，
        提交游标反而被拖慢（实测 12 章 / 并发 4 时吞吐掉到一半）。lane 与
        并发一一对应时，每个 lane 都能稳定拿到一次请求额度，游标按章节顺序
        前进。

        章节不预先轮转分派：#657 实测 10/7/5/4/3/2 批的六章、并发 4 时，
        轮转得到 13/9/5/4 的 lane 负载，最长 lane 决定墙钟，短 lane 提前
        空闲。改为共享游标后由空闲 lane 直接领下一章（章节内仍严格顺序）。
        """
        return max(1, min(len(self._groups), self._concurrency))

    def _claim_group(self) -> Optional[SectionGroup]:
        """取下一章；没有剩余章节时返回 ``None``（空闲 lane 直接退出）。"""
        with self._cond:
            if self._group_cursor >= len(self._groups):
                return None
            group = self._groups[self._group_cursor]
            self._group_cursor += 1
            return group

    def _run_lane(self) -> None:
        try:
            while True:
                group = self._claim_group()
                if group is None:
                    return
                staged: List[Tuple[int, List[Mapping[str, Any]]]] = []
                for bi in group.batch_indexes:
                    if not self._acquire_window(bi):
                        return
                    try:
                        context = None
                        if self._pair_context is not None:
                            context = self._pair_context(bi, staged, group)
                        bundle = self._prepare(bi, context)
                        pairs = [dict(pair) for pair in
                                 ((bundle or {}).get("batch_pairs") or ())]
                    except BaseException as exc:  # noqa: BLE001 - 交给消费者按序抛出
                        self._record_error(bi, exc)
                        return
                    staged.append((bi, pairs))
                    from folith import usage_caps
                    with self._cond:
                        if isinstance(bundle, dict) and bundle.get("usage_cap_stop"):
                            if self._cap_error is None:
                                self._cap_error = usage_caps.cap_error(
                                    bundle.get("usage_cap_message"))
                            self._pending[bi] = bundle
                            self._cond.notify_all()
                            return
                        self._pending[bi] = bundle
                        self._cond.notify_all()
        finally:
            with self._cond:
                self._active_lanes = max(0, self._active_lanes - 1)
                self._cond.notify_all()

    def _acquire_window(self, bi: int) -> bool:
        while True:
            with self._cond:
                if self._cancelled.is_set():
                    return False
                if bi < self._next_commit:
                    # 已被消费者提交过（同一批次不会重复调度）；不再占用窗口。
                    return False
                if (self._in_flight < self._window
                        or bi == self._next_commit):
                    self._in_flight += 1
                    self._max_in_flight = max(self._max_in_flight, self._in_flight)
                    return True
                self._cond.wait(_POLL_SECONDS)

    def _record_error(self, bi: int, exc: BaseException) -> None:
        from folith import usage_caps
        with self._cond:
            if usage_caps.is_cap_stop(exc) and self._cap_error is None:
                self._cap_error = exc
            self._errors.setdefault(bi, exc)
            self._in_flight = max(0, self._in_flight - 1)
            self._cond.notify_all()

    def _await_bundle(self, bi: int) -> Any:
        if self._pause_check is not None:
            self._pause_check()
        while True:
            with self._cond:
                error = self._errors.get(bi)
                if error is not None:
                    raise error
                bundle = self._pending.pop(bi, _UNSET)
                if bundle is not _UNSET:
                    return bundle
                if self._cancelled.is_set():
                    raise RuntimeError(self._cancel_message)
                if self._active_lanes == 0:
                    if self._cap_error is not None:
                        raise self._cap_error
                    # 所有 lane 都已结束却没有产出这一批：不再等待一个永远
                    # 不会到来的 bundle（例如上下文装配抛出的非预期异常）。
                    raise RuntimeError(
                        f"批次调度中止：第 {bi + 1} 批没有产出（lane 已全部退出）")
                if self._cancel_check is not None:
                    from folith import usage_caps
                    try:
                        cancelled = self._cancel_check()
                    except Exception as exc:
                        if not usage_caps.is_cap_stop(exc):
                            raise
                        cancelled = False
                    if cancelled:
                        self._cancelled.set()
                        self._cond.notify_all()
                        raise RuntimeError(self._cancel_message)
                self._cond.wait(_POLL_SECONDS)
