"""Application-owned update state; closing Settings never abandons a download."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from folith.desktop import updates
from . import i18n, preferences, support


class UpdateController(QObject):
    changed = Signal()
    restartRequested = Signal()

    def __init__(self, runner, *, cache_dir: Path, parent=None):
        super().__init__(parent)
        self.runner = runner
        self.cache_dir = cache_dir
        self.state = "idle"
        self.message = ""
        self.detail = ""
        self.notes = ""
        self.date = ""
        self.latest = ""
        self.url = ""
        self.received = self.total = 0
        self.manifest = None
        self.package = None
        self._manifest_fetch_version = ""
        self._manifest_auto_download = False
        self._manifest_explicit_download = False
        self._cancel = threading.Event()
        self.native = None
        self._native_failed = False

    def _set(self, state, message, detail=""):
        self.state, self.message, self.detail = state, message, detail
        self.changed.emit()

    @property
    def one_click(self) -> bool:
        """This build can download and install the offered version by itself."""
        return bool(self.manifest) or self._native_ready()

    def _native_ready(self) -> bool:
        return not self._native_failed and updates.macos_available()

    def seed_from_notice(
        self,
        latest: str,
        url: str,
        notes: str = "",
        *,
        date: str = "",
        auto_download: bool = False,
        explicit_download: bool = False,
        on_manifest_error=None,
    ) -> None:
        """Populate release metadata discovered by the launch check (#518).

        Never overwrites an active download, verified package, or an existing
        manifest for the same version.  On Windows frozen builds, kicks off
        background manifest verification so the one-click download button lights
        up without requiring a second manual check.  ``auto_download`` follows
        the current preference when the manifest arrives; ``explicit_download``
        is an explicit user action and ignores the preference.  When
        ``on_manifest_error`` is given and no verified manifest can be loaded,
        it is invoked so the caller can surface fallback guidance instead of
        failing silently.
        """
        version = str(latest or "").strip()
        if not version:
            return
        if self.state in {"checking", "downloading", "cancelling", "ready", "native"}:
            return
        from folith import privacy_mode
        blocked = privacy_mode.privacy_mode_blocks("update_check")
        if blocked:
            self._set("failed", i18n.tr('隐私模式已拦截检查更新。'), blocked)
            return
        if self.state == "newer" and self.latest == version:
            if self.manifest is not None:
                if explicit_download or (auto_download and preferences.update_auto_download()):
                    self.download()
                return
            if self._manifest_fetch_version == version:
                self._manifest_auto_download = self._manifest_auto_download or bool(auto_download)
                self._manifest_explicit_download = (
                    self._manifest_explicit_download or bool(explicit_download))
                return
        self.latest = version
        self.url = str(url or "")
        self.notes = str(notes or "")
        self.date = str(date or "")
        self.manifest = None
        self.package = None
        message = i18n.tr('有新版本 {v0}。', v0=self.latest)
        if self._native_ready():
            # Sparkle fetches and verifies its own signed feed on request.
            self._set("newer", message)
            if explicit_download:
                self.check()
            return
        if not updates.windows_available():
            message += " " + i18n.tr('此版本尚未配置应用内更新。')
            self._set("newer", message)
            if on_manifest_error is not None:
                on_manifest_error()
            return
        self._set("newer", message)
        if self.runner is None:
            if on_manifest_error is not None:
                on_manifest_error()
            return
        self._manifest_fetch_version = version
        self._manifest_auto_download = bool(auto_download)
        self._manifest_explicit_download = bool(explicit_download)

        def work():
            return updates.fetch_manifest(version)

        def done(manifest):
            if self._manifest_fetch_version != version:
                return
            self._manifest_fetch_version = ""
            auto = self._manifest_auto_download
            explicit = self._manifest_explicit_download
            self._manifest_auto_download = False
            self._manifest_explicit_download = False
            if self.latest != version or self.state != "newer":
                return
            self.manifest = manifest
            if not manifest:
                self._set("newer", i18n.tr('有新版本 {v0}。', v0=self.latest) + " "
                          + i18n.tr('此版本尚未配置应用内更新。'))
                if on_manifest_error is not None:
                    on_manifest_error()
                return
            self.changed.emit()
            if explicit or (auto and preferences.update_auto_download()):
                self.download()

        def failed(msg, _detail):
            if self._manifest_fetch_version != version:
                return
            self._manifest_fetch_version = ""
            self._manifest_auto_download = False
            self._manifest_explicit_download = False
            if self.latest != version or self.state != "newer":
                return
            self.manifest = None
            self._set("newer", i18n.tr('有新版本 {v0}。', v0=self.latest) + " "
                      + i18n.tr('此版本尚未配置应用内更新。'), msg)
            if on_manifest_error is not None:
                on_manifest_error()

        self.runner.submit(work, on_done=done, on_error=failed, label="fetch-update-manifest")

    def check(self):
        if self.state in {"checking", "downloading", "cancelling"}:
            return
        from folith import privacy_mode
        blocked = privacy_mode.privacy_mode_blocks("update_check")
        if blocked:
            self._set("failed", i18n.tr('隐私模式已拦截检查更新。'), blocked)
            return
        if self._native_ready():
            try:
                from .sparkle import SparkleUpdater
                if self.native is None:
                    self.native = SparkleUpdater(self.restartRequested.emit)
                self.native.check()
                self._set("native", i18n.tr('请在更新窗口中继续。'))
                return
            except Exception:  # noqa: BLE001 - the plain check still offers the download page
                self._native_failed = True
        self._set("checking", i18n.tr('正在检查…'))
        self.package = None

        def work():
            result = support.check_for_update(support.about_view()["version"])
            if result["state"] == "newer" and updates.windows_available():
                result["manifest"] = updates.fetch_manifest(result["latest"])
            return result

        def done(result):
            self.latest = result.get("latest", "")
            self.url = result.get("url", "")
            self.notes = result.get("notes", "")
            self.date = str(result.get("date", ""))
            self.manifest = result.get("manifest")
            state = result["state"]
            message = {"newer": i18n.tr('有新版本 {v0}。', v0=self.latest),
                       "current": i18n.tr('已经是最新版本。'),
                       "failed": i18n.tr('无法检查更新，请稍后再试。')}[state]
            if state == "newer" and self.manifest is None:
                message += " " + i18n.tr('此版本尚未配置应用内更新。')
            self._set(state, message, result.get("message", ""))
            if state == "newer" and self.manifest is not None and preferences.update_auto_download():
                self.download()

        self.runner.submit(work, on_done=done, on_error=self._failed, label="check-update")

    def download(self):
        if self.state == "newer" and self._native_ready():
            self.check()  # Sparkle's window downloads, verifies and installs
            return
        if self.state not in {"newer", "download-failed", "cancelled"} or not getattr(self, "manifest", None):
            return
        from folith import privacy_mode
        blocked = privacy_mode.privacy_mode_blocks("update_download")
        if blocked:
            self._set("download-failed", i18n.tr('隐私模式已拦截更新下载。'), blocked)
            return
        self._cancel = threading.Event()
        self.received = 0
        self.total = self.manifest["size"]
        self._set("downloading", i18n.tr('正在下载更新…'))

        def progress(done, total):
            self.received, self.total = done, total
            self.changed.emit()

        def done(package):
            self.package = package
            self._set("ready", i18n.tr('更新已下载并验证，重启后安装。'))

        def failed(message, detail):
            if self._cancel.is_set():
                self._set("cancelled", i18n.tr('下载已取消。'))
            else:
                self._set("download-failed", i18n.tr('更新下载失败，请重试。'), message)

        self.runner.submit(updates.download, self.manifest, self.cache_dir, cancel=self._cancel,
                           on_done=done, on_error=failed, on_progress=progress, label="download-update")

    def cancel(self):
        if self.state == "downloading":
            self._cancel.set()
            self._set("cancelling", i18n.tr('正在取消下载…'))

    def _failed(self, message, detail):
        self._set("failed", i18n.tr('无法检查更新，请稍后再试。'), message)

    def install(self, paths):
        if self.native:
            self.native.resume()
        elif self.package:
            updates.launch_windows_update(self.package, data_dir=paths.data_dir, log_dir=paths.log_dir)
        else:
            raise updates.UpdateError("No verified update is ready")
