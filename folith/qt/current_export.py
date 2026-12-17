"""Export the current working translation without blocking the window.

The delivery bundle is built once on a worker thread, checked against the real
produced file names, and written on a worker thread.  When a same-name conflict
exists the existing overwrite confirmation asks first and reuses the already
built bytes after confirmation.  The fake progress bar uses the existing
``ProgressTrack`` in the workbench header (or the busy dialog off-workbench):
it starts fast, slows down as it approaches 90%, fills on completion, and
freezes without completing while a confirmation or a failure interrupts it.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from folith.application import commands as _commands

from . import adapter, i18n, motion


def _translation_fingerprint(state: dict) -> str:
    payload = {
        "pairs": state.get("pairs") or [],
        "p3_md": state.get("p3_md") or "",
    }
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    except (TypeError, ValueError):
        raw = repr(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _translation_changed(job_id: str, baseline: str) -> bool:
    try:
        state = adapter.load_state(job_id) or {}
    except Exception:  # noqa: BLE001 - a vanished job must not break the result
        return False
    return _translation_fingerprint(state) != baseline


def _write_assets(dest_dir: Path, planned: list[tuple[str, bytes]]) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, data in planned:
        target = dest_dir / name
        adapter._write_bytes_atomically(target, data)
        written.append(target)
    return written


def _build_worker(job_id: str, destination: str, config) -> dict:
    state = adapter.load_state(job_id)
    if not state.get("p2_done"):
        raise adapter.AdapterError("这个任务还没有可导出的译文。")
    baseline = _translation_fingerprint(state)
    source_name = str(state.get("filename") or "")
    bundle = _commands.build_working_delivery_bundle(
        job_id, state, target_lang=str(state.get("target_lang") or ""),
        provider=config.provider if config else "", model=config.model if config else "")
    dest_dir = Path(destination).expanduser()
    missing = [adapter.delivery_file_name(source_name, name)
               for name, data in bundle.items() if data is None]
    if missing:
        raise adapter.AdapterError(
            "以下文件没有生成，未导出任何内容：" + "、".join(sorted(missing))
            + "。请检查任务配置后重试。")
    planned = [(adapter.delivery_file_name(source_name, name), data)
               for name, data in bundle.items() if data is not None]
    conflicts = sorted(name for name, _data in planned
                       if (dest_dir / name).exists())
    if conflicts:
        return {"phase": "needs_confirm", "destination": str(dest_dir),
                "planned": planned, "conflicts": conflicts, "baseline": baseline}
    written = _write_assets(dest_dir, planned)
    return {"phase": "done", "destination": str(dest_dir), "written": written,
            "changed": _translation_changed(job_id, baseline)}


def _write_worker(destination: str, planned: list[tuple[str, bytes]],
                  job_id: str, baseline: str) -> dict:
    dest_dir = Path(destination).expanduser()
    written = _write_assets(dest_dir, planned)
    return {"phase": "done", "destination": str(dest_dir), "written": written,
            "changed": _translation_changed(job_id, baseline)}


class _ExportCopy(QObject):
    def __init__(self, window, job_id: str, target: str, in_header: bool) -> None:
        super().__init__(window)
        self.window = window
        self.job_id = job_id
        self.target = str(target)
        self.active = True
        self._header = in_header
        self._dialog = None
        self._track = None
        self._pending = None
        self._on_finish = None
        self._progress = 0
        self._phase_base = 0
        self._phase_started = 0.0
        self._static = motion.reduced()
        self._timer = QTimer(self)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self._tick)
        self._settle_timer = QTimer(self)
        self._settle_timer.setInterval(16)
        self._settle_timer.timeout.connect(self._settle)
        self._full_settled = False

    # ---- lifecycle -----------------------------------------------------
    def begin(self) -> None:
        self._start_busy(i18n.tr('正在导出当前译文…'))
        self._start_progress()
        try:
            self.window.runner.submit(
                _build_worker, self.job_id, self.target, self.window.config,
                on_done=self._built, on_error=self._failed, label=i18n.tr('导出'))
        except Exception as exc:  # noqa: BLE001 - keep the busy state from sticking
            self._failed(str(exc), "")

    def _start_busy(self, message: str) -> None:
        if self._header:
            bench = self.window.workbench
            bench.begin_operation(self.job_id, message, quiet=True)
            self._track = bench.progress
        else:
            self._dialog = self.window._busy(message)
            self._track = getattr(self._dialog, "progress", None)

    def _end_busy(self) -> None:
        if self._header:
            bench = self.window.workbench
            bench.end_operation(self.job_id)
            self._hide_track()
        elif self._dialog is not None:
            self._dialog.close()
            self._dialog = None

    def _hide_track(self) -> None:
        if not self._header:
            return
        bench = self.window.workbench
        if bench.job_id != self.job_id:
            return
        if not bench.operation_active(self.job_id):
            bench.run_status.track.setVisible(False)
            bench.run_status.percent.setVisible(False)

    def _release(self) -> None:
        self._timer.stop()
        self._settle_timer.stop()
        self.active = False
        if getattr(self.window, "_export_copy_flow", None) is self:
            self.window._export_copy_flow = None
        self.deleteLater()

    # ---- progress ------------------------------------------------------
    def _start_progress(self) -> None:
        self._static = motion.reduced()
        if self._static:
            if self._track is not None and not self._header:
                self._track.setRange(0, 0)
            return
        self._phase_base = self._progress
        self._phase_started = time.monotonic()
        self._tick()
        self._timer.start()

    def _tick(self) -> None:
        if not self.active or self._static:
            return
        elapsed = time.monotonic() - self._phase_started + 0.18
        span = max(0, 90 - self._phase_base)
        value = min(90, int(round(
            self._phase_base + span * (1.0 - math.exp(-elapsed / 1.5)))))
        if value > self._progress:
            self._progress = value
            self._apply_progress()

    def _apply_progress(self) -> None:
        if self._header:
            self.window.workbench.set_operation_progress(
                self.job_id, self._progress, 100)
        elif self._track is not None:
            self._track.setRange(0, 100)
            self._track.setValue(self._progress)

    def _stop_progress(self) -> None:
        self._timer.stop()

    def _show_full(self) -> None:
        self._progress = 100
        if self._header:
            self.window.workbench.set_operation_progress(self.job_id, 100, 100)
        elif self._track is not None:
            self._track.setRange(0, 100)
            self._track.setValue(100)

    # ---- worker callbacks ---------------------------------------------
    def _built(self, result) -> None:
        if not self.active or not isinstance(result, dict):
            return
        self._stop_progress()
        if result.get("phase") == "needs_confirm":
            self._pending = result
            decision = self.window._confirm_overwrite(
                self.job_id, self.target, kind=i18n.tr('导出'),
                conflicts=list(result.get("conflicts") or []),
                notify_cancel=False)
            if not self.active:
                return
            if decision is not True:
                self._cancel()
                return
            self._resume_write()
            return
        self._complete_ok(result)

    def _resume_write(self) -> None:
        pending = self._pending or {}
        self._pending = None
        self._phase_base = self._progress
        self._phase_started = time.monotonic()
        if not self._static:
            self._timer.start()
        try:
            self.window.runner.submit(
                _write_worker, pending.get("destination") or self.target,
                pending.get("planned") or [], self.job_id,
                pending.get("baseline") or "",
                on_done=self._written, on_error=self._failed,
                label=i18n.tr('导出'))
        except Exception as exc:  # noqa: BLE001
            self._failed(str(exc), "")

    def _written(self, result) -> None:
        if not self.active or not isinstance(result, dict):
            return
        self._stop_progress()
        self._complete_ok(result)

    def _complete_ok(self, result: dict) -> None:
        self._pending = None
        self._show_full()
        self._on_finish = lambda: self._show_success(result)
        self._full_settled = False
        if self._static:
            QTimer.singleShot(0, self, self._finish)
        else:
            self._settle_timer.start()

    def _settle(self) -> None:
        if not self.active or self._on_finish is None:
            self._settle_timer.stop()
            return
        track = self._track
        if track is not None and getattr(
                track, "value_animating", lambda: False)():
            return
        if not self._full_settled:
            self._full_settled = True
            return
        self._settle_timer.stop()
        self._finish()

    def _finish(self) -> None:
        self._settle_timer.stop()
        callback = self._on_finish
        self._on_finish = None
        if callback is not None:
            callback()

    def _show_success(self, result: dict) -> None:
        written = result.get("written") or []
        message = i18n.tr('已导出 {v0} 个文件到 {v1}（未冻结交付，仅供查看）。',
                          v0=len(written), v1=self.target)
        if result.get("changed"):
            message += i18n.tr('导出期间译文有改动，本次导出的是开始导出时的版本。')
        self._end_busy()
        self.window._notice(message, job_id=self.job_id)
        self._hide_track()
        self._release()

    def _cancel(self) -> None:
        self._stop_progress()
        self._end_busy()
        self._pending = None
        self.window._notice(
            i18n.tr('已取消{v0}（未覆盖任何文件）。', v0=i18n.tr('导出')),
            job_id=self.job_id)
        self._hide_track()
        self._release()

    def _failed(self, message, detail="") -> None:
        if not self.active:
            return
        self._stop_progress()
        self._end_busy()
        self._pending = None
        self.window._failure(
            i18n.tr('{v0}失败', v0=i18n.tr('导出')), str(message), str(detail),
            job_id=self.job_id)
        self._hide_track()
        self._release()


def start(window) -> None:
    existing = getattr(window, "_export_copy_flow", None)
    if existing is not None and existing.active:
        return
    job_id = window._current_job_id
    if not job_id:
        return
    bench = window.workbench
    in_header = (window.stack.currentWidget() is bench and job_id == bench.job_id)
    if in_header and bench.operation_active(job_id):
        window._notice(i18n.tr('上一个操作还在进行，请等它完成。'), error=True,
                       job_id=job_id)
        return
    target = window._choose_directory(i18n.tr('选择导出目录'))
    if not target:
        window._notice(i18n.tr('已取消导出。'))
        return
    flow = _ExportCopy(window, job_id, str(target), in_header)
    window._export_copy_flow = flow
    flow.begin()
