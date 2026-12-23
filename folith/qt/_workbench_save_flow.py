"""Background warm-up and non-blocking edit-save flow (#1009).

The heavy per-segment delivery validation cache and the first-save baseline
are warmed off the GUI thread after a task opens; the warm-up yields between
chunks and is cooperatively cancelled on task switch, delete or window close.
Edit saves are queued in submission order and never lock the workbench: the
UI shows a lightweight "saving" state until the durable write lands, then
acknowledges the saved row, and a failure keeps the text as a draft and is
visible.
"""
from __future__ import annotations

import dataclasses
import threading

from . import adapter, i18n
from . import _save_timing
from . import _workbench_save_projection as _save_projection


def _repetitions_automated() -> bool:
    try:
        from . import bootstrap
        return bool(bootstrap.automation())
    except Exception:  # noqa: BLE001 - automation flag is best effort
        return False


class _WorkbenchSaveFlowMixin:
    # ================= background warm-up =================
    def _warmup_init(self) -> None:
        if hasattr(self, "_warmup_token"):
            return
        self._warmup_token = 0
        self._warmup_in_flight = False
        self._warmup_pending = None
        self._warmup_job_id = ""
        self._warmup_signature = ""
        self._warmup_cancel = None
        self._warmup_event = threading.Event()
        self._warmup_event.set()

    def _cancel_workbench_warmup(self) -> None:
        self._warmup_init()
        self._warmup_token += 1
        cancel = self._warmup_cancel
        if cancel is not None:
            cancel.set()
        event = getattr(self, "_warmup_event", None)
        if event is not None:
            event.set()
        self._warmup_cancel = None
        self._warmup_in_flight = False
        self._warmup_pending = None
        self._warmup_job_id = ""
        self._warmup_signature = ""
        if hasattr(self, "workbench"):
            self._set_save_status("")

    def _loading_delivery_preview(self, state: dict) -> dict:
        return _save_projection.loading_preview(state)

    def _start_workbench_warmup(self, job_id: str, state: dict,
                                signature: str = "") -> None:
        self._warmup_init()
        self._cancel_workbench_warmup()
        if not job_id or not isinstance(state, dict) or not state:
            return
        token = self._warmup_token
        cancel = threading.Event()
        done_event = threading.Event()
        self._warmup_cancel = cancel
        self._warmup_event = done_event
        self._warmup_in_flight = True
        self._warmup_job_id = job_id
        self._warmup_signature = str(signature or "")
        snapshot = dict(state)
        config = dataclasses.replace(self.config)

        def read():
            from folith import incremental_delivery as _incremental
            from folith.application import workspace as _workspace

            report = _incremental.warm_delivery_validation_cache(
                snapshot, job_id=job_id, should_cancel=cancel.is_set)
            if report is None or cancel.is_set():
                return None
            _workspace.warm_save_baseline(
                job_id, snapshot, should_cancel=cancel.is_set)
            if cancel.is_set():
                return None
            return adapter.delivery_preview(
                job_id, config, state=snapshot, validation=report,
                reconcile=False)

        def done(preview) -> None:
            done_event.set()
            if token != self._warmup_token:
                return
            self._warmup_in_flight = False
            self._warmup_cancel = None
            if preview is None or cancel.is_set() or self._closing_accepted:
                return
            if job_id != self._current_job_id or self._open_request is not None:
                return
            try:
                if adapter.state_signature(job_id) != self._warmup_signature:
                    return
            except Exception:  # noqa: BLE001 - a failed stat only drops the warm-up
                return
            current_state = self._cached_state
            if not isinstance(current_state, dict) or not current_state:
                return
            self._delivery_cache.prime(job_id, preview)
            if self._cached_models is not None and self._cached_models[0] is current_state:
                models = {**self._cached_models[1], "delivery": preview}
                self._cached_models = (current_state, models)
                self._cached_models_key = self._workbench_models_key(
                    job_id, self._cached_signature)
            _save_projection.apply_delivery_preview(
                self.workbench, job_id, current_state, preview)
            self._sync_menu_state()

        def failed(message: str, _detail: str) -> None:
            done_event.set()
            if token != self._warmup_token:
                return
            self._warmup_in_flight = False
            self._warmup_cancel = None
            try:
                self._log(f"workbench warmup failed: {message}")
            except Exception:  # noqa: BLE001 - diagnostics must not break the UI
                pass

        self.runner.submit(read, on_done=done, on_error=failed,
                           label="workbench-warmup")
        self._update_save_status()

    # ================= save status =================
    def _set_save_status(self, text: str) -> None:
        _save_projection.update_window_save_status(self, text)

    def _update_save_status(self, *, saved_index: int | None = None) -> None:
        current = self._current_job_id
        pending = False
        if current:
            if (getattr(self, "_edit_in_flight", False)
                    and getattr(self, "_edit_job_id", "") == current):
                pending = True
            if any(job == current for job, _index, _text in self._edit_queue):
                pending = True
        if pending:
            _save_projection.update_window_save_status(self, i18n.tr('正在保存…'))
        elif (saved_index is not None and current
              and getattr(self, "_edit_job_id", "") == current):
            _save_projection.update_window_save_status(self, i18n.tr('已保存'))
        else:
            _save_projection.update_window_save_status(self, "")

    # ================= edit save queue =================
    def submit_edit(self, index: int) -> None:
        """提交一段人工修改：写盘在后台进行，界面立即继续。

        写入大任务的状态（几十 MB）在主线程上要好几秒，「保存并下一段」每一段都会
        卡住。现在按提交顺序逐个在后台保存；落盘之前，这一行先显示刚提交的译文。
        编辑框里的文字在提交前已经由 ``flush_draft`` 写进草稿，后台保存中途退出也不丢。
        """
        job_id = self._current_job_id
        if not job_id or index < 0:
            return
        seq = _save_timing.begin_save(self, job_id, index)
        previous = _save_timing.enter(seq)
        started = _save_timing.start(seq)
        try:
            # Persist any uncommitted editor text before the background writer
            # takes the state lock; otherwise the 1.5 s autosave timer can later
            # block the GUI thread waiting for that same lock.
            self.workbench.flush_draft()
            text = self.workbench.draft_text()
            # A newer edit invalidates any projection still in flight and closes
            # the delivery gate until the new state's pre-check lands.
            self._cancel_save_projection()
            self.workbench._mark_delivery_stale(clear_blocking=False)
            self._sync_menu_state()
            self.workbench.show_saved_locally(index, text)
            self._edit_queue.append((job_id, index, text))
            self._update_save_status()
            if not self._edit_in_flight:
                self._edit_idle.start()  # (re)start: a burst of saves writes after the last
        finally:
            _save_timing.record(seq, "ui.submit_edit", started)
            _save_timing.leave(previous)

    def _start_queued_edits(self) -> None:
        if not self._edit_in_flight:
            self._save_next_edit()

    def edits_pending(self) -> bool:
        """还有提交了但还没落盘的修改（测试与退出流程用）。"""
        return self._edit_in_flight or bool(self._edit_queue)

    def flush_edits_now(self) -> None:
        """Start writing queued edits without waiting for the GUI to be idle."""
        self._edit_idle.stop()
        self._start_queued_edits()

    def _save_next_edit(self) -> None:
        if not self._edit_queue:
            self._edit_in_flight = False
            return
        self._edit_in_flight = True
        job_id, index, text = self._edit_queue.pop(0)
        seq = _save_timing.next_queued_save(self)
        self._edit_job_id = job_id
        self._update_save_status()

        def done(payload) -> None:
            previous = _save_timing.enter(seq)
            started = _save_timing.start(seq)
            repetition_others = None
            new_state = payload
            if (isinstance(payload, tuple) and len(payload) == 2
                    and isinstance(payload[0], dict)):
                new_state, repetition_others = payload
            try:
                if job_id == self._current_job_id:
                    latest_for_segment = not any(
                        queued_job == job_id and queued_index == index
                        for queued_job, queued_index, _ in self._edit_queue)
                    if latest_for_segment:
                        self.workbench.settle_saved(index, sync_footer=False)
                    if isinstance(new_state, dict) and new_state:
                        self.workbench.apply_saved_edit(index, new_state)
                    if latest_for_segment:
                        self.workbench.confirm_saved(index)
                    self._notice(i18n.tr('已提交人工修改。修改会进入交付内容，需要重新审校后才能交付。'), job_id=job_id)
                    if isinstance(new_state, dict) and new_state:
                        # The writer hands back the state it just saved (its own
                        # copy): adopt it locally and let the worker rebuild the
                        # whole-document projections.  The grid only changed one
                        # row; the delivery gate is closed until that result lands.
                        self._cached_state = new_state
                        self._cached_signature = adapter.saved_state_signature(job_id, new_state)
                        self._cached_models = None
                        self._cached_models_key = None
                        self._rows_cache = None
                        if not self._edit_queue:
                            self._request_save_projection(
                                job_id, new_state, timing_seq=seq)
                    else:
                        self.refresh_workbench()
                    self._offer_repetitions(
                        job_id, index, state=new_state,
                        others=repetition_others)
                self._save_next_edit()
                if job_id == self._current_job_id and not self._edit_in_flight:
                    self._update_save_status(saved_index=index)
            finally:
                _save_timing.record(seq, "save.done_callback", started)
                _save_timing.finish(self, seq, "save_done", unless_waiting=True)
                _save_timing.leave(previous)

        def failed(message: str, detail: str) -> None:
            previous = _save_timing.enter(seq)
            started = _save_timing.start(seq)
            try:
                if job_id == self._current_job_id:
                    if not any(queued_job == job_id and queued_index == index
                               for queued_job, queued_index, _ in self._edit_queue):
                        self.workbench.settle_saved(index)
                        self.workbench.save_failed(index, message)
                    # Show what is really on disk, but read it on the worker: the
                    # synchronous version blocked the GUI for a full state load on
                    # every failed save (P2-11).
                    self.refresh_workbench_soon()
                self._failure(i18n.tr('无法提交'), message, detail, job_id=job_id)
                self._save_next_edit()
                if job_id == self._current_job_id and not self._edit_in_flight:
                    self._update_save_status()
            finally:
                _save_timing.record(seq, "save.failed_callback", started)
                _save_timing.finish(self, seq, "save_failed")
                _save_timing.leave(previous)

        # The window's cached state is only a hint for the adapter's pre-checks.
        # It can lag the disk by up to one poll interval: a run can finish and the
        # user edit a segment before the next 1 s poll refreshes the cache, and a
        # stale hint then makes the adapter's "translation not produced yet"
        # pre-check reject a perfectly valid edit.  Drop the hint whenever it no
        # longer matches the state on disk; the worker reads the authoritative
        # state itself, and the core re-reads it again when it saves.
        hint = self._cached_state if job_id == self._current_job_id else None
        hint_signature = self._cached_signature if hint is not None else None
        if hint is not None and adapter.state_signature(job_id) != self._cached_signature:
            hint = None
            hint_signature = None
        extra = {"state_signature": hint_signature} if hint_signature is not None else {}
        wait_warmup = None
        if (getattr(self, "_warmup_in_flight", False)
                and getattr(self, "_warmup_job_id", "") == job_id):
            wait_warmup = getattr(self, "_warmup_event", None)

        def write():
            started = _save_timing.start(seq)
            try:
                if wait_warmup is not None:
                    wait_warmup.wait()
                new_state = adapter.submit_edit(job_id, index, text, state=hint,
                                                **extra)
                if (isinstance(new_state, dict) and new_state
                        and not _repetitions_automated()):
                    try:
                        others = adapter.repetitions(job_id, index, state=new_state)
                    except Exception:  # noqa: BLE001 - optional offer only
                        others = None
                    return (new_state, others)
                return new_state
            finally:
                _save_timing.record(seq, "worker.write", started)

        self.runner.submit(write, on_done=done, on_error=failed, label="submit-edit")
