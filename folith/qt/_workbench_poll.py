"""Workbench polling / refresh scheduling split from window.py (#655, pure move).

Behaviour is unchanged: these are the same methods, on a mixin base of
``MainWindow``.  Only the file they live in moves; no shared UI is forked.
"""
from __future__ import annotations

import time

from shiboken6 import isValid


def _window_module():
    from . import window
    return window
from pathlib import Path


from . import i18n
from ._workbench_save_flow import _WorkbenchSaveFlowMixin  # noqa: F401 - re-export for window
from . import _save_timing
from . import _workbench_save_projection as _save_projection
from ._workbench_review_render import review_facts_live



class _WorkbenchPollMixin:
    #: Let the save completion repaint finish before worker projections start.
    SAVE_PROJECTION_DELAY_MS = 80

    # ================= workbench =================
    def _poll(self) -> None:
        if self._opening_job_id:
            return
        if self.stack.currentWidget() is self.workbench:
            self._poll_workbench()
        else:
            self._home_counter += 1
            if self._home_counter >= _window_module().HOME_REFRESH_SECONDS:
                self._home_counter = 0
                self._refresh_home_async()
                self.refresh_pending_badge()

    @staticmethod
    def _state_started(state: dict) -> bool:
        """任务是否已经开始——与 ``_window_module().adapter.task_started`` 同一条规则。

        这里用**已经读到内存的 state** 判断，避免为每次后台轮询多读一次磁盘。
        """
        return bool(state.get("p1_done") or state.get("p2_done")
                    or state.get("pipeline_config") or state.get("source_paras"))

    def run_style_profile(self, automatic: bool = False) -> None:
        """智能画像：后台抽样读原文并请求一次模型，结果交回准备面板。

        ``automatic``：进入「准备」时自动触发的那一次。失败只写在面板的状态行里，
        不弹对话框打断用户（用户随时可以手动再点「智能画像」）。
        """
        job_id = self._current_job_id
        if not job_id:
            return
        panel = self.workbench.setup_panel
        panel.set_style_busy(True)

        def done(result) -> None:
            if self._current_job_id != job_id:
                # 准备面板是各任务共用的：结果属于提交时的任务，切走后不能写进
                # 另一个任务的面板（否则「接受推荐」会把 A 的风格设给 B）。
                return
            panel.set_style_recommendation(result)
            if automatic:
                return
            for warning in (result or {}).get("warnings") or []:
                self._notice(i18n.tr_dynamic(str(warning)), error=True, job_id=job_id)

        def failed(message: str, detail: str) -> None:
            if self._current_job_id == job_id:
                panel.set_style_busy(False)
                panel.style_status.setText(i18n.tr_dynamic(message))
            if automatic:
                return
            self._failure(i18n.tr('智能画像未完成'), message, detail, job_id=job_id)

        self.runner.submit(_window_module().adapter.quick_style_profile, job_id, self.config,
                           on_done=done, on_error=failed, label="style-profile")

    def open_import_wizard(self) -> None:
        """#150：打开导入校验向导（TMX/TBX/XLSX/CSV），导入后刷新项目页。

        与 ``add_termbase`` 互不影响：那条把术语挂到当前任务，这条把资产导入
        项目记忆/术语库并展示校验报告。这里只刷新项目列表（后台读取），不碰
        工作台的增量刷新路径。

        #363（P0-9c）之后导入在向导关闭后仍会继续写库，因此这里守住两件事：

        * 进程内已有向导导入在写库时**不再打开第二个向导**。旧代码里界面被
          冻到导入结束、点不了第二次，那是偶然的数据保护；#363 修好冻结后，
          关闭 → 重开就能并发写同一本任务。判定用 ``import_wizard`` 的进程级
          导入状态，不依赖某个对话框对象是否还活着；
        * 导入中关闭向导时明确告诉用户"导入仍在后台"：只在 ``qt-client.log``
          里记一笔，用户会以为关闭就是取消。提示走任务库状态行 + 现有通知，
          不新造界面。
        """
        if _window_module().import_wizard.imports_in_progress():
            self._notice(
                i18n.tr('上一次导入仍在后台进行，请等它完成后再打开导入向导。'),
                task=False)
            return
        dialog = _window_module().import_wizard.ImportWizardDialog(self)
        try:
            dialog.exec()
        finally:
            if dialog.import_abandoned:
                message = i18n.tr(
                    '导入仍在后台进行：关闭向导不会取消它，完成后请刷新「项目」页查看结果。')
                # 状态行留在任务库（3 秒通知会被错过），通知负责当场可见。
                self.home.set_status(message)
                self._notice(message, task=False)
            if dialog.controller.report:
                self.refresh_projects()

    def add_termbase(self, path: str = "") -> None:
        """译前准备里添加术语库（xlsx/csv/tbx）或翻译记忆（tmx）。"""
        job_id = self._current_job_id
        if not job_id:
            return
        if not path:
            if _window_module()._automation():
                self._notice(i18n.tr('添加术语库：自动化运行不打开系统面板，请直接提供文件路径。'))
                return
            path, _ = _window_module().QFileDialog.getOpenFileName(
                self, i18n.tr('选择术语库文件'), str(Path.home()),
                i18n.tr('术语库与翻译记忆 (*.xlsx *.csv *.tbx *.tmx)'))
            if not path:
                return
        try:
            result = _window_module().adapter.attach_termbase(job_id, path)
        except _window_module().adapter.AdapterError as exc:
            self._failure(i18n.tr('无法添加术语库'), str(exc))
            return
        if result["kind"] == "tm":
            self._notice(i18n.tr('已导入 {v0} 条翻译记忆（跳过 {v1} 条）。', v0=result["count"],
                                 v1=result.get("skipped", 0)))
        else:
            self._notice(i18n.tr('已添加术语库「{v0}」：{v1} 条术语。', v0=result["name"],
                                 v1=result["count"]))
        self.refresh_workbench(force=True)

    def add_literature(self, paths: list[str] | None = None) -> None:
        """学术模式的译前准备：添加报告用的参考资料。"""
        job_id = self._current_job_id
        if not job_id:
            return
        if not paths:
            if _window_module()._automation():
                self._notice(i18n.tr('添加参考资料：自动化运行不打开系统面板，请直接提供文件路径。'))
                return
            paths, _ = _window_module().QFileDialog.getOpenFileNames(
                self, i18n.tr('选择参考资料'), str(Path.home()),
                i18n.tr('参考资料 (*.pdf *.docx *.md *.markdown *.txt *.bib *.ris *.json)'))
            if not paths:
                return
        try:
            result = _window_module().adapter.attach_literature(job_id, list(paths))
        except _window_module().adapter.AdapterError as exc:
            self._failure(i18n.tr('无法添加参考资料'), str(exc))
            return
        message = i18n.tr('已添加 {v0} 条参考资料来源。', v0=result["count"])
        if result["warnings"]:
            message += " " + " ".join(i18n.tr_dynamic(w) for w in result["warnings"])
        self._notice(message)
        self.refresh_workbench(force=True)

    def remove_literature(self) -> None:
        job_id = self._current_job_id
        if not job_id:
            return
        try:
            _window_module().adapter.remove_literature(job_id)
        except _window_module().adapter.AdapterError as exc:
            self._failure(i18n.tr('无法移除参考资料'), str(exc))
            return
        self._notice(i18n.tr('已移除参考资料。'))
        self.refresh_workbench(force=True)

    def remove_termbase(self) -> None:
        job_id = self._current_job_id
        if not job_id:
            return
        try:
            _window_module().adapter.remove_termbase(job_id)
        except _window_module().adapter.AdapterError as exc:
            self._failure(i18n.tr('无法移除术语库'), str(exc))
            return
        self._notice(i18n.tr('已移除术语库。'))
        self.refresh_workbench(force=True)

    def _load_setup(self, job_id: str, state: dict) -> None:
        """给工作台准备「译前准备」数据；已开始的任务则收起准备面。

        目录（预设 / 交付项 / OCR / 项目 / 目标语言）在进程内只读一次；视图每次
        按任务状态重建。``WorkbenchView.set_setup`` 在视图数据与上次完全相同时
        跳过 ``setup_panel.load()``（等数据相等守卫）；``setup_panel.load``
        在同一任务内对用户已主动修改过的字段组（策略 / 交付）做脏保护——两层守卫
        共同确保后台轮询不会把用户正在准备面板上勾选的内容重置掉。
        """
        from . import usage_cap_ui
        usage_cap_ui.ensure_workbench(self, self.workbench)
        controller = getattr(self, "_usage_cap_ui", None)
        if controller is not None:
            controller.on_task_switched(job_id)
        if self._state_started(state):
            self.workbench.set_setup(None)
            return
        if not self._setup_choices_loaded:
            self.workbench.set_setup_choices(_window_module().adapter.setup_choices())
            self._setup_choices_loaded = True
        self.workbench.set_setup(_window_module().adapter.task_setup_view(self.config, job_id, state))
        from folith import local_models
        self.workbench.setup_panel.set_connection_problem(self.config.connection_problem())
        self.workbench.setup_panel.set_review_family_hint(self.config)
        self.workbench.setup_panel.set_local_cost(local_models.config_uses_local_model(self.config))
        self._auto_style_profile(job_id)

    def _auto_style_profile(self, job_id: str) -> None:
        """进入一个还没开始的任务时，自动抽样读一次原文：推荐风格，并识别原文语言。

        只在模型连接可用时做、每个任务在本次运行里只做一次（抽样最多识别前 3 页，
        费用有上限）；脚本化运行不自动调用模型。结果由用户在「准备」页确认或修改。
        """
        if job_id in self._auto_profiled or _window_module()._automation():
            return
        if self.config.connection_problem():
            return
        self._auto_profiled.add(job_id)
        self.run_style_profile(automatic=True)

    def _workbench_models_key(self, job_id: str, signature: str) -> tuple:
        """Inputs that can change independently of the translation snapshot."""
        try:
            stat = _window_module().adapter.core.runtime_state_path(job_id).stat()
            runtime_signature = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            runtime_signature = None
        return (job_id, signature, runtime_signature, _window_module().adapter.drafts_signature(job_id),
                _window_module().adapter.activity_signature(job_id), self.workbench.terms_open())

    # ================= saved-edit background projections =================
    def _cancel_save_projection(self) -> None:
        """Invalidate any in-flight/newer saved-edit projection."""
        self._save_projection_token += 1
        pending = self._save_projection_pending
        self._save_projection_pending = None
        if pending is not None:
            _save_timing.finish(
                self, pending[3] if len(pending) > 3 else 0, "canceled")

    def _request_save_projection(self, job_id: str, state: dict,
                                 timing_seq: int = 0) -> None:
        """Compute whole-document review/delivery off-thread for one saved edit."""
        self._save_projection_token += 1
        previous = self._save_projection_pending
        if previous is not None:
            _save_timing.finish(
                self, previous[3] if len(previous) > 3 else 0, "superseded")
        self._save_projection_pending = (
            self._save_projection_token, job_id, dict(state), timing_seq)
        _save_timing.mark_waiting(timing_seq)
        # Start the background projection after the post-save UI has painted.
        # Its Python work competes for the GIL with every Python paintEvent;
        # starting it in the same event-loop turn stretched a 10 ms repaint to
        # 50+ ms locally and to more than a second on Windows (#1009/OC-396).
        self._later(self.SAVE_PROJECTION_DELAY_MS, self._kick_save_projection)

    def _kick_save_projection(self) -> None:
        if self._save_projection_in_flight or not self._save_projection_pending:
            return
        if self._state_load_in_flight:
            if not getattr(self, "_save_projection_kick_pending", False):
                self._save_projection_kick_pending = True

                def retry() -> None:
                    self._save_projection_kick_pending = False
                    self._kick_save_projection()

                self._later(20, retry)
            return
        pending = self._save_projection_pending
        token, job_id, state = pending[0], pending[1], pending[2]
        timing_seq = pending[3] if len(pending) > 3 else 0
        self._save_projection_pending = None
        if (job_id != self._current_job_id or self._open_request is not None
                or self._closing_accepted):
            _save_timing.finish(self, timing_seq, "dropped")
            return
        adapter = _window_module().adapter
        self._save_projection_in_flight = True
        self._state_load_in_flight = True
        count_occurrences = self.workbench.terms_open()
        review_active = review_facts_live(self.workbench)
        rebaseline_delta = bool(
            adapter.delta_enabled()
            and self._delta_feed is not None
            and self._delta_model is not None
            and self._delta_job_id == job_id)
        delta_indexes = list(getattr(self.workbench, "_saved_delta_indexes", ()))

        def read():
            started = _save_timing.start(timing_seq)
            # Shallow copy only (taken at enqueue): a deepcopy would hold the
            # GIL; the GUI thread must not mutate _cached_state's nested
            # objects in place.
            try:
                snapshot = state
                models = adapter.workbench_models(
                    job_id, snapshot, count_occurrences=count_occurrences)
                _save_projection.attach_projection_facts(models, snapshot, review_active)
                models["delivery"] = adapter.delivery_preview(
                    job_id, self.config, state=snapshot)
                delta_payload = None
                if adapter.delta_enabled():
                    if rebaseline_delta and delta_indexes:
                        # O(1) re-baseline: the edited row(s) plus the saved state
                        # signature.  Rebuilding 10k rows on every save was a
                        # measurable share of save→settled and GIL contention.
                        try:
                            drafts = adapter.load_drafts(job_id)
                            delta_payload = ("rebaseline", delta_indexes, drafts)
                        except Exception:  # noqa: BLE001 - fall back to a full model
                            delta_payload = None
                    if delta_payload is None:
                        try:
                            delta_payload = self._prepare_delta_open(job_id, snapshot)
                        except Exception:  # noqa: BLE001 - delta is an optimization only
                            delta_payload = None
                return (snapshot, models, adapter.state_signature(job_id), delta_payload)
            finally:
                _save_timing.record(timing_seq, "worker.save_projection", started)

        def apply_done(payload) -> None:
            self._save_projection_in_flight = False
            self._state_load_in_flight = False
            if (token != self._save_projection_token
                    or job_id != self._current_job_id
                    or self._open_request is not None
                    or self._closing_accepted
                    or payload is None):
                self._kick_save_projection()
                self._flush_pending_poll()
                return
            resolved, models, signature, delta_payload = payload
            if signature != self._cached_signature:
                # The disk moved while the worker was computing; never paint
                # a newer save over an older snapshot.
                self._kick_save_projection()
                self._flush_pending_poll()
                return
            _window_module().adapter.bind_state_hint(job_id, resolved, signature)
            self._cached_state = resolved
            self._cached_signature = signature
            self._cached_models = (resolved, models)
            self._cached_models_key = self._workbench_models_key(job_id, signature)
            self._delivery_cache.prime(job_id, models["delivery"])
            runtime_view = (models.get("runtime")
                            or adapter.runtime_view(job_id, resolved))
            snapshots = models.get("snapshots") or []
            self._last_runtime_status = str(runtime_view.get("status") or "")
            if delta_payload is not None and isinstance(delta_payload, tuple) \
                    and delta_payload and delta_payload[0] == "rebaseline":
                _, indexes, drafts = delta_payload
                model = self._delta_model
                rebaselined = bool(
                    model is not None and self._delta_feed is not None
                    and all(model.replace_segment_from_state(
                        resolved, index, drafts) for index in indexes))
                if rebaselined:
                    cursor = int(resolved.get("journal_cursor") or 0)
                    self._delta_feed.start(cursor_seq=cursor)
                    self._delta_applied_seq = cursor
                    self._delta_first_poll = True
                else:
                    try:
                        delta_payload = self._prepare_delta_open(job_id, resolved)
                    except Exception:  # noqa: BLE001 - delta is an optimization only
                        delta_payload = None
                    if delta_payload is not None:
                        self._install_delta_open(job_id, delta_payload)
                self.workbench._saved_delta_indexes = []
            elif delta_payload is not None:
                self._install_delta_open(job_id, delta_payload)
                self.workbench._saved_delta_indexes = []
            self.workbench.apply_projection(
                job_id, resolved, runtime_view, snapshots,
                models=models, refresh_delivery=True)
            self._sync_menu_state()
            self._sync_minimum_size()
            self._delta_projection_at = time.monotonic()
            self._kick_save_projection()
            self._flush_pending_poll()

        def done(payload) -> None:
            previous = _save_timing.enter(timing_seq)
            started = _save_timing.start(timing_seq)
            try:
                apply_done(payload)
            finally:
                _save_timing.record(timing_seq, "save_projection.done_callback", started)
                _save_timing.finish(self, timing_seq, "projection_done")
                _save_timing.leave(previous)

        def failed(message: str, _detail: str) -> None:
            started = _save_timing.start(timing_seq)
            self._save_projection_in_flight = False
            self._state_load_in_flight = False
            try:
                self._log(f"save projections failed: {message}")
            except Exception:  # noqa: BLE001 - diagnostics must not break the UI
                pass
            _save_timing.record(timing_seq, "save_projection.failed_callback", started)
            _save_timing.finish(self, timing_seq, "projection_failed")
            self._kick_save_projection()
            self._flush_pending_poll()

        self.runner.submit(read, on_done=done, on_error=failed,
                           label="save-projections")

    # ================= workbench polling: incremental vs whole-state =================
    def _poll_workbench(self) -> None:
        """Timer path: apply only the batches committed since the last poll.

        The pipeline appends one record per committed batch to
        ``state_journal.jsonl`` (A1, #324).  Reading that record and updating
        the rows it names costs O(batch); reading and rebuilding the whole
        state cost O(book) and is now reserved for the cases that genuinely
        need it: opening a task, a structural edit, a sequence gap, an external
        snapshot, or a permanent feed fallback.  ``FOLITH_WORKBENCH_DELTA=0``
        puts the window back on the whole-state path exactly as before.
        """
        job_id = self._current_job_id
        if not job_id:
            return
        if self._open_request is not None:
            return  # The open worker is already building these projections.
        if not getattr(self, "_force_full_poll", False) and (
                getattr(self, "_edit_in_flight", False)
                or getattr(self, "_edit_queue", ())):
            # A save worker is writing this edit.  The save completion path
            # re-baselines the delta model and starts the projection, so a
            # parallel poll would only see our own snapshot change and trigger
            # a redundant whole-state resync (measured as 1.5 s spikes every
            # few saves in the 10k probe).  An explicit forced refresh (failed
            # save) still runs.
            return
        if self._state_load_in_flight:
            # A read (feed suffix, whole state or slow projection) is running.
            # Remember the request so it is re-issued the moment that read
            # settles: a poll that arrives while one is in flight must not be
            # silently dropped, otherwise "one poll after a change converges"
            # stops being true (the observed flake in the 2026-11-11 A/B).
            self._pending_poll = True
            return
        if self._force_full_poll:
            # ``refresh_workbench_soon`` asked for the disk truth without
            # blocking the GUI thread (P2-11): run the whole-state read now,
            # on the worker, instead of letting the delta feed short-circuit it.
            self._force_full_poll = False
            self._poll_workbench_full(force=True)
            return
        if self._delta_ready(job_id):
            self._poll_workbench_delta(job_id)
            return
        self._poll_workbench_full()

    # -- incremental path -------------------------------------------------
    def _delta_ready(self, job_id: str) -> bool:
        """Whether this job can be polled incrementally right now."""
        if not _window_module().adapter.delta_enabled():
            return False
        if self._delta_legacy_job == job_id:
            return False
        if self._delta_feed is not None and self._delta_job_id == job_id:
            return True
        return self._open_delta_state(job_id)

    def _open_delta_state(self, job_id: str) -> bool:
        """Create the feed/read model from the state the window already holds."""
        state = self._cached_state
        if not state:
            return False
        try:
            payload = self._prepare_delta_open(job_id, state)
        except Exception as exc:  # noqa: BLE001 - the legacy path must keep working
            self._log(f"workbench delta disabled for {job_id}: {type(exc).__name__}: {exc}")
            self._delta_legacy_job = job_id
            return False
        self._install_delta_open(job_id, payload)
        return True

    @staticmethod
    def _prepare_delta_open(job_id: str, state: dict):
        adapter = _window_module().adapter
        feed = adapter.new_delta_feed(job_id)
        model = adapter.new_workbench_model()
        adapter.reset_workbench_model(model, state, adapter.load_drafts(job_id))
        cursor = int(state.get("journal_cursor") or 0)
        feed.start(cursor_seq=cursor)
        return feed, model, cursor

    def _install_delta_open(self, job_id: str, payload) -> None:
        feed, model, cursor = payload
        self._delta_feed = feed
        self._delta_model = model
        self._delta_job_id = job_id
        self._delta_applied_seq = cursor
        self._delta_first_poll = True
        self._delta_projection_at = time.monotonic()

    def _drop_delta_state(self) -> None:
        """Forget the incremental state; the next tick rebuilds from a full load."""
        self._delta_feed = None
        self._delta_model = None
        self._delta_job_id = ""
        self._delta_applied_seq = 0
        self._delta_first_poll = False
        self._delta_projection_in_flight = False
        self.workbench._saved_delta_indexes = []

    def _poll_workbench_delta(self, job_id: str) -> None:
        """Read the journal suffix on a worker, apply the delta on the GUI."""
        feed = self._delta_feed
        model = self._delta_model
        if feed is None or model is None:
            self._poll_workbench_full()
            return
        if self._delta_first_poll:
            # The state was just loaded and the feed starts at its journal
            # cursor, so this read is a stat plus (normally) nothing.  Doing it
            # inline closes the window where a task opened and the next action
            # raced a background poll that had not run yet.
            self._delta_first_poll = False
            cached_state = self._cached_state
            try:
                result = feed.poll(previous_pair=model.previous_pair,
                                   worker_active=_window_module().adapter.job_is_alive(job_id))
                runtime = _window_module().adapter.runtime_view(job_id, cached_state)
                drafts = (_window_module().adapter.load_drafts(job_id)
                          if isinstance(result, _window_module().adapter.DeltaBatch) else None)
            except Exception as exc:  # noqa: BLE001 - fall back, never break the UI
                self._log(f"workbench delta first poll failed: {type(exc).__name__}: {exc}")
                self._resync_from_full(job_id)
                return
            self._apply_feed_result(job_id, result, runtime, drafts)
            return
        self._state_load_in_flight = True
        worker_active = _window_module().adapter.job_is_alive(job_id)
        cached_state = self._cached_state

        def read():
            result = feed.poll(previous_pair=model.previous_pair,
                               worker_active=worker_active)
            runtime = _window_module().adapter.runtime_view(job_id, cached_state)
            drafts = (_window_module().adapter.load_drafts(job_id)
                      if isinstance(result, _window_module().adapter.DeltaBatch) else None)
            return result, runtime, drafts

        def done(payload) -> None:
            self._state_load_in_flight = False
            if (job_id != self._current_job_id or self._open_request is not None
                    or self._closing_accepted or self._delta_feed is not feed):
                return
            result, runtime, drafts = payload
            self._apply_feed_result(job_id, result, runtime, drafts)
            self._flush_pending_poll()

        def failed(_message: str, _detail: str) -> None:
            self._state_load_in_flight = False
            self._flush_pending_poll()

        self.runner.submit(read, on_done=done, on_error=failed,
                           label="poll-delta")

    def _apply_feed_result(self, job_id: str, result, runtime: dict,
                           drafts: dict | None) -> None:
        """React to one fed result: delta, idle tick, or whole-state fallback."""
        if isinstance(result, _window_module().adapter.DeltaIdle):
            self.workbench.apply_runtime(runtime)
            self._sync_menu_state()
            self._maybe_slow_projection(job_id, ())
            return
        if isinstance(result, _window_module().adapter.DeltaBatch):
            if int(result.seq) <= self._delta_applied_seq:
                return                      # stale read: never go backwards
            try:
                applied = _window_module().adapter.apply_workbench_delta(self._delta_model, result, drafts)
            except _window_module().adapter.WorkbenchNeedResync as exc:
                self._log(f"workbench delta resync ({exc.reason})")
                self._resync_from_full(job_id)
                return
            except Exception as exc:  # noqa: BLE001 - one bad delta must not freeze the view
                # A delta the read model cannot apply is a correctness problem,
                # not a reason to keep showing stale rows: fall back to the
                # authoritative state and keep the reason in the log.
                self._log(f"workbench delta failed ({type(exc).__name__}: {exc})")
                self._resync_from_full(job_id)
                return
            self._delta_applied_seq = int(result.seq)
            counts = _window_module().adapter.document_counts(self._delta_model)
            changed = self.workbench.apply_delta(
                job_id, applied.rows, list(applied.positions), counts=counts,
                runtime=runtime, domains=applied.domains or result.domains,
                counters=result.counters)
            if not changed:
                self._resync_from_full(job_id)
                return
            self._sync_menu_state()
            self._sync_minimum_size()
            self._maybe_slow_projection(
                job_id, applied.domains or result.domains,
                runtime=runtime, force_terminal=True)
            return
        if isinstance(result, _window_module().adapter.DeltaSnapshotChanged):
            if result.worker_active:
                # The pipeline still owns the task: its snapshot is its own
                # compaction of records we have already applied (an external
                # save is refused while `.worker.lock` is held), so the rows are
                # current and the journal cursor keeps moving.  Rebuilding the
                # whole state here would freeze the workbench once per snapshot
                # cadence for no new information.
                #
                # A write that never reaches the journal (stage switch, glossary
                # freeze) is not lost by returning: the slow projection reloads
                # the authoritative state on its own cadence, so it lands within
                # _window_module().DELTA_PROJECTION_SECONDS.  See _maybe_slow_projection().
                return
            self._log("workbench snapshot resync (no live worker)")
            self._resync_from_full(job_id)
            return
        if isinstance(result, _window_module().adapter.DeltaResyncRequired):
            if result.permanent:
                self._delta_legacy_job = job_id
                self._log(f"workbench delta permanently disabled: {result.reason}")
            else:
                self._log(f"workbench delta resync: {result.reason}")
            self._resync_from_full(job_id)
            return
        if isinstance(result, _window_module().adapter.DeltaLegacyMode):
            self._delta_legacy_job = job_id
            self._resync_from_full(job_id)
            return

    def _flush_pending_poll(self) -> None:
        """Re-issue a poll that arrived while a read was in flight."""
        if not self._pending_poll or self._state_load_in_flight:
            return
        self._pending_poll = False
        self._poll_workbench()

    def _repoll_if_changed(self, job_id: str, signature: str) -> None:
        """Re-poll once when the state advanced while a read was in flight.

        "One poll after a change converges" is the workbench contract the old
        synchronous path had.  With background reads a second writer can land
        between the read and its `done` callback; instead of leaving the window
        stale until the next 1 s tick, schedule one follow-up poll.  This is
        event/state driven, not a sleep-based settle window.
        """
        if self._repoll_pending:
            return
        try:
            current = _window_module().adapter.state_signature(job_id)
        except Exception:  # noqa: BLE001 - a failed stat must not break the UI
            return
        if current == signature:
            return
        self._repoll_pending = True

        def again() -> None:
            self._repoll_pending = False
            if (job_id == self._current_job_id and not self._state_load_in_flight
                    and not self._opening_job_id and not self._closing_accepted):
                self._poll_workbench()

        self._later(0, again)

    def _resync_from_full(self, job_id: str) -> None:
        """Drop the incremental state and reload the authoritative one."""
        self._drop_delta_state()
        if job_id == self._current_job_id:
            self._poll_workbench_full()

    # -- slow, whole-document projections ---------------------------------
    def _maybe_slow_projection(self, job_id: str, domains, *, runtime=None,
                               force_terminal: bool = False) -> None:
        """Refresh the O(document) panels on their own cadence (not per batch)."""
        if self._delta_projection_in_flight:
            return
        if (getattr(self, "_warmup_in_flight", False)
                and getattr(self, "_warmup_job_id", "") == job_id):
            # The cancellable warm-up is building the same whole-document
            # delivery validation cache; a parallel slow projection would run
            # the full validator twice and contend for the GIL (#1009).
            return
        status = str((runtime or self.workbench._last_runtime or {}).get("status") or "")
        terminal = status in ("completed", "failed", "cancelled", "interrupted",
                              "stalled", "idle_incomplete")
        terminal_change = bool(force_terminal and terminal
                               and status != self._last_runtime_status)
        slow = {"review", "delivery", "followup", "terms", "academic",
                "details", "activity"}
        due = (bool(slow & set(domains or ())) or terminal_change
               or self._delivery_cache.due(job_id)
               or time.monotonic() - self._delta_projection_at >= _window_module().DELTA_PROJECTION_SECONDS)
        if not due:
            return
        self._delta_projection_in_flight = True
        # The old poll made "a projection is being prepared" observable through
        # _state_load_in_flight; keep that contract so callers (and tests) that
        # wait for a settled workbench wait for the projections too.
        self._state_load_in_flight = True
        count_occurrences = self.workbench.terms_open()
        review_active = review_facts_live(self.workbench)
        refresh_delivery = terminal_change
        save_token = self._save_projection_token

        def read():
            state = _window_module().adapter.load_workbench_state(job_id)
            if not state:
                return None
            models = _window_module().adapter.workbench_models(
                job_id, state, count_occurrences=count_occurrences)
            _save_projection.attach_projection_facts(models, state, review_active)
            models["delivery"] = self._delivery_cache.refresh(
                job_id, self.config, state)
            # Signature observed *with* the state, so a write that lands while
            # the projection is being prepared is detected on `done`.
            return state, models, _window_module().adapter.state_signature(job_id)

        def done(payload) -> None:
            self._delta_projection_in_flight = False
            if save_token != self._save_projection_token:
                self._state_load_in_flight = False
                self._kick_save_projection()
                self._flush_pending_poll()
                return
            if (job_id != self._current_job_id or self._open_request is not None
                    or self._closing_accepted or payload is None):
                self._state_load_in_flight = False
                self._kick_save_projection()
                return
            state, models, signature = payload
            self._cached_state = state
            self._cached_signature = signature
            self._cached_models = (state, models)
            self._cached_models_key = self._workbench_models_key(
                job_id, self._cached_signature)
            runtime_view = models.get("runtime") or _window_module().adapter.runtime_view(job_id, state)
            snapshots = models.get("snapshots") or []
            self._last_runtime_status = str(runtime_view.get("status") or "")
            # A start that only exists in state.json (``p1_done``,
            # ``source_paras``: neither reaches the journal) lands here and
            # nowhere else, and ``_task_started()`` reads the setup view.  Only a
            # real transition pays for this: the slow cadence must not rebuild
            # the prepare sheet every _window_module().DELTA_PROJECTION_SECONDS.
            if self._state_started(state) != self.workbench.task_started():
                self._load_setup(job_id, state)

            def projection_ui_idle() -> None:
                self._state_load_in_flight = False
                if self._closing_accepted:
                    return
                workbench = getattr(self, "workbench", None)
                if workbench is None or not isValid(workbench):
                    return
                self._kick_save_projection()
                self._flush_pending_poll()
                if job_id == self._current_job_id:
                    self._repoll_if_changed(job_id, signature)

            try:
                self.workbench.apply_projection(
                    job_id, state, runtime_view, snapshots, models=models,
                    refresh_delivery=refresh_delivery)
                # ``apply_projection`` paints the panels in deferred idle slices.
                # Keep the read observable as in flight until those slices land,
                # otherwise a settled workbench can still show the previous
                # delivery preview on event loops that dispatch the queued timer
                # on the next turn (Linux/offscreen CI flake).
                self.workbench._proj_ui.set_on_idle(projection_ui_idle)
            except Exception as exc:  # noqa: BLE001 - a bad render must not wedge polling
                self._state_load_in_flight = False
                try:
                    self._log(f"projection apply failed: {type(exc).__name__}: {exc}")
                except Exception:  # noqa: BLE001 - diagnostics must not raise again
                    pass
                workbench = getattr(self, "workbench", None)
                if workbench is not None and isValid(workbench):
                    workbench._proj_ui.cancel()
                    if not self._closing_accepted:
                        self._kick_save_projection()
                        self._flush_pending_poll()
                return
            self._sync_menu_state()
            self._delta_projection_at = time.monotonic()

        def failed(_message: str, _detail: str) -> None:
            self._delta_projection_in_flight = False
            self._state_load_in_flight = False
            self._kick_save_projection()
            # A poll that arrived while this projection was in flight must still
            # run: the other two read paths (poll-state, poll-delta) re-issue it
            # here as well.  Without it a failed projection swallowed that tick
            # and the workbench waited out the next 1 s timer for nothing.
            self._flush_pending_poll()

        self.runner.submit(read, on_done=done, on_error=failed,
                           label="poll-projections")

    # -- legacy path ------------------------------------------------------
    def _poll_workbench_full(self, *, force: bool = False) -> None:
        """Timer path: read a changed state off the GUI thread, then refresh.

        Every batch the pipeline writes changes the state; parsing and copying it
        on the GUI thread froze the workbench for ~0.35 s per batch on a book.
        Explicit ``refresh_workbench()`` calls stay synchronous (callers expect
        the fresh state at once) unless they go through
        ``refresh_workbench_soon()``; ``force`` carries that request here so the
        apply is exactly as wide as a forced synchronous refresh would have been.
        """
        job_id = self._current_job_id
        if not job_id or self._state_load_in_flight:
            return
        signature = _window_module().adapter.state_signature(job_id)
        models_key = self._workbench_models_key(job_id, signature)
        cached_state = self._cached_state
        if (signature == self._cached_signature
                and models_key == self._cached_models_key
                and self._cached_models is not None
                and self._cached_models[0] is cached_state
                and not self._delivery_cache.due(job_id)):
            # The signature did not move: the disk state *is* the cached one, so
            # a forced re-apply does not need to read it again.
            self.refresh_workbench(force=force, preloaded=True)
            return
        cached_at_start = self._cached_signature
        self._state_load_in_flight = True

        count_occurrences = self.workbench.terms_open()
        review_active = review_facts_live(self.workbench)

        def read():
            state = (cached_state if signature == cached_at_start
                     else _window_module().adapter.load_workbench_state(job_id))
            if not state:
                return state, None
            models = _window_module().adapter.workbench_models(
                job_id, state, count_occurrences=count_occurrences)
            _save_projection.attach_projection_facts(models, state, review_active)
            # The delivery preview walks the whole document, the most expensive
            # projection: it refreshes on its own cadence and the other polls
            # keep the last result (the panel only repaints on change).
            models["delivery"] = self._delivery_cache.refresh(
                job_id, self.config, state)
            return state, models

        def done(payload) -> None:
            self._state_load_in_flight = False
            if (job_id != self._current_job_id or self._open_request is not None
                    or self._closing_accepted):
                return
            # An explicit refresh/edit can finish while this background read is
            # still preparing its review queue. Keep that newer GUI snapshot.
            if self._cached_signature not in (cached_at_start, signature):
                return
            state, models = payload
            if (not state or (cached_at_start != signature
                              and self._cached_signature == signature)):
                # Unreadable (refresh reports it) or already refreshed meanwhile.
                self.refresh_workbench()
                return
            if (cached_at_start == signature
                    and self._cached_state is not cached_state):
                return  # An explicit refresh replaced the state during this poll.
            self._cached_state = state
            self._cached_signature = signature
            self._cached_models = (state, models)
            self._cached_models_key = models_key
            self.refresh_workbench(force=force, preloaded=True, models=models)
            self._repoll_if_changed(job_id, signature)
            self._flush_pending_poll()

        def failed(_message: str, _detail: str) -> None:
            self._state_load_in_flight = False
            self._flush_pending_poll()

        self.runner.submit(read, on_done=done, on_error=failed,
                           label="poll-state")

    def refresh_workbench_soon(self) -> None:
        """Re-read the task from disk **without** blocking the GUI thread (P2-11).

        For callers whose only requirement is "the disk is the truth again" and
        who do not need the fresh state in hand when the call returns: a failed
        save has to undo its optimistic row, but nobody reads the state it
        returns.  Doing that read synchronously cost a full ``load_job_state``
        (parse + deep copy) on the GUI thread -- ~1.1 s per failed save on a
        10,000-segment task, and the failure path is exactly where a retry loop
        keeps landing.

        The whole-state read happens on the worker (``_poll_workbench_full``);
        the apply that follows is as wide as ``refresh_workbench(force=True)``
        (setup panel, delivery re-validation, rows), so callers keep the
        behaviour they had.  A read already in flight still serialises: the flag
        makes the *next* poll take the full path.
        """
        job_id = self._current_job_id
        if not job_id or self._opening_job_id:
            return
        # The incremental cursor must restart from the snapshot this read
        # produces, otherwise the next delta lands on rows it already replaced.
        self._drop_delta_state()
        self._force_full_poll = True
        self._poll_workbench()
