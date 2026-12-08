"""Settings section for one-click Ollama / LM Studio local model integration (#489)."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QSpinBox, QVBoxLayout, QWidget)

from folith import local_models
from . import bootstrap, components, i18n, icons, preferences, style
from . import theme as theme_module

_PREF_OLLAMA_PORT = "localModels/ollamaPort"
_PREF_LM_STUDIO_PORT = "localModels/lmStudioPort"


def _saved_port(key: str, default: int) -> int:
    """Read a saved port. An unreadable store falls back to *default*.

    Only ``OSError`` is a settings-store failure (the directory cannot be
    created). Tests supply a real ``QSettings``; programming errors propagate.
    """
    try:
        raw = preferences.settings().value(key, default)
    except OSError:
        raw = default
    return local_models.validate_port(raw, default)


def _store_port(key: str, port: int) -> None:
    """Persist a port. Disk failures are best-effort; other errors propagate."""
    try:
        preferences.settings().setValue(key, int(port))
    except OSError:
        return


def _thinking_badge_text(thinking: str) -> str:
    if thinking == local_models.THINKING_SUPPORTED:
        return i18n.tr('思考：支持')
    if thinking == local_models.THINKING_UNSUPPORTED:
        return i18n.tr('思考：不支持')
    return i18n.tr('思考：未知')


def _service_reason_text(service: local_models.ServiceDetection) -> str:
    # privacy_blocked must name the loopback-only rule. A LAN host is still
    # "local" for cost and API keys (is_local_endpoint) and is not loopback.
    if service.reason_key == "privacy_blocked":
        return i18n.tr(
            '隐私模式已拦截：只放行本机回环（localhost / 127.0.0.1），局域网地址会被拦截。')
    if service.reason_key == "timeout":
        return i18n.tr('连接超时：端口 {v0} 无响应，请确认 {v1} 已启动。',
                       v0=service.port, v1=service.name)
    if service.reason_key == "no_models":
        return i18n.tr('{v0} 服务运行中，但尚未下载可用模型。', v0=service.name)
    if service.reason_key == "http_error":
        return i18n.tr('{v0} 端口 {v1} 返回异常响应，请检查服务状态或端口设置。',
                       v0=service.name, v1=service.port)
    return i18n.tr('未检测到运行中的 {v0}（端口 {v1} 无法连接）。',
                   v0=service.name, v1=service.port)


class LocalModelsPanel(QWidget):
    """设置 · 模型页中的「本地模型」区：检测 Ollama / LM Studio 并一键指派用途。"""

    assignRequested = Signal(object, str, str)  # (ServiceDetection, model_id, role)
    detectionFinished = Signal(dict)

    ROLE_BUTTONS = (
        ("translation", "翻译"),
        ("reviewer", "审校"),
        ("auxiliary", "辅助"),
    )
    COLLAPSE_AFTER = 4

    def __init__(self, runner, parent: QWidget | None = None, *,
                 timeout: float = local_models.DEFAULT_TIMEOUT_S) -> None:
        super().__init__(parent)
        self.setObjectName("localModelsPanel")
        self.runner = runner
        self._timeout = float(timeout)
        self._seq = 0
        self._busy = False
        self._detected_once = False
        self._expanded: set[str] = set()
        self._results: dict[str, local_models.ServiceDetection] = {}
        self._active_bindings: dict[str, tuple[str, str]] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xs"])

        self.refresh_button = QPushButton(i18n.tr('重新检测'))
        style.set_button(self.refresh_button, "plain", small=True)
        self.refresh_button.setIcon(icons.icon("refresh", 14, "accent"))
        self.refresh_button.setIconSize(QSize(14, 14))
        self.refresh_button.clicked.connect(self.detect)

        self.ollama_port_box = self._make_port_box(
            _saved_port(_PREF_OLLAMA_PORT, local_models.DEFAULT_OLLAMA_PORT),
            i18n.tr('Ollama 端口'),
        )
        self.lm_studio_port_box = self._make_port_box(
            _saved_port(_PREF_LM_STUDIO_PORT, local_models.DEFAULT_LM_STUDIO_PORT),
            i18n.tr('LM Studio 端口'),
        )
        self.ollama_port_box.editingFinished.connect(self._on_ports_changed)
        self.lm_studio_port_box.editingFinished.connect(self._on_ports_changed)

        self.group = components.FormGroup()
        layout.addWidget(self.group)

        self.feedback_label = components.StatusLabel("", "done", wrap=True)
        self.feedback_label.dot.hide()
        self.feedback_label.setVisible(False)
        layout.addWidget(self.feedback_label)

        self._render()

    @staticmethod
    def _make_port_box(value: int, accessible_name: str) -> QSpinBox:
        box = QSpinBox()
        box.setRange(1, 65535)
        box.setValue(int(value))
        box.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        box.setFixedWidth(74)
        box.setAccessibleName(accessible_name)
        return box

    def ollama_port(self) -> int:
        return int(self.ollama_port_box.value())

    def lm_studio_port(self) -> int:
        return int(self.lm_studio_port_box.value())

    def set_ports(self, *, ollama_port: int | None = None,
                  lm_studio_port: int | None = None) -> None:
        if ollama_port is not None:
            self.ollama_port_box.setValue(
                local_models.validate_port(ollama_port, local_models.DEFAULT_OLLAMA_PORT))
            _store_port(_PREF_OLLAMA_PORT, self.ollama_port())
        if lm_studio_port is not None:
            self.lm_studio_port_box.setValue(
                local_models.validate_port(lm_studio_port, local_models.DEFAULT_LM_STUDIO_PORT))
            _store_port(_PREF_LM_STUDIO_PORT, self.lm_studio_port())

    def set_active_bindings(self, profiles: list[dict], roles: dict,
                            role_models: dict) -> None:
        """Highlight buttons whose (base_url, model_id) is already bound to a role."""
        bindings: dict[str, tuple[str, str]] = {}
        by_id = {str(p.get("id") or ""): p for p in (profiles or [])}
        for role, _label in self.ROLE_BUTTONS:
            profile = by_id.get(str((roles or {}).get(role) or ""))
            if not profile:
                continue
            base = str(profile.get("base_url") or "").rstrip("/")
            model = str((role_models or {}).get(role) or profile.get("model") or "").strip()
            if base and model:
                bindings[role] = (base, model)
        if bindings != self._active_bindings:
            self._active_bindings = bindings
            if self._results:
                self._render()

    def show_feedback(self, message: str, tone: str = "done") -> None:
        self.feedback_label.set_status(message, tone)
        self.feedback_label.setVisible(bool(str(message or "").strip()))

    def set_results(self, results: dict[str, local_models.ServiceDetection]) -> None:
        """Directly populate detection results (used by detection callback & tests)."""
        self._results = dict(results or {})
        self._busy = False
        self._detected_once = True
        self.refresh_button.setEnabled(True)
        self._render()

    def ensure_detected(self) -> None:
        """Run one automatic background detection when opening the Models page interactively."""
        if self._detected_once or self._busy or bootstrap.automation():
            return
        self.detect()

    def _on_ports_changed(self) -> None:
        _store_port(_PREF_OLLAMA_PORT, self.ollama_port())
        _store_port(_PREF_LM_STUDIO_PORT, self.lm_studio_port())

    def detect(self) -> None:
        """Probe Ollama & LM Studio in the background without blocking the GUI."""
        self._on_ports_changed()
        self._seq += 1
        token = self._seq
        self._busy = True
        self._detected_once = True
        self.refresh_button.setEnabled(False)
        self._render()

        ollama_port = self.ollama_port()
        lm_port = self.lm_studio_port()

        def done(results) -> None:
            if token != self._seq:
                return
            try:
                self.set_results(results or {})
                self.detectionFinished.emit(dict(self._results))
            except RuntimeError:
                return

        def failed(message: str, _detail: str) -> None:
            if token != self._seq:
                return
            try:
                self._busy = False
                self.refresh_button.setEnabled(True)
                self.show_feedback(i18n.tr('本地模型检测失败：{v0}', v0=message), "error")
                self._render()
            except RuntimeError:
                return

        self.runner.submit(
            local_models.detect_all,
            ollama_port=ollama_port,
            lm_studio_port=lm_port,
            timeout=self._timeout,
            on_done=done,
            on_error=failed,
            label="detect-local-models",
        )

    def _open_doc(self, url: str) -> None:
        if not url:
            return
        from folith import privacy_mode
        blocked = privacy_mode.privacy_mode_blocks("external_link", url=url)
        if blocked:
            self.show_feedback(i18n.tr('隐私模式已开启，已拦截外链访问。'), "attention")
            return
        QDesktopServices.openUrl(QUrl(url))

    def _toggle_expand(self, service_id: str) -> None:
        if service_id in self._expanded:
            self._expanded.discard(service_id)
        else:
            self._expanded.add(service_id)
        self._render()

    def _build_header(self) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                               theme_module.SPACE["sm"], theme_module.SPACE["xs"])
        row.setSpacing(theme_module.SPACE["sm"])
        title = QLabel(i18n.tr('本地模型'))
        style.set_text_role(title, "section")
        row.addWidget(title)
        badge = style.Chip(i18n.tr('本地 · 0 费用'), "muted")
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        row.addWidget(self.refresh_button)
        return holder

    def _build_ports_row(self) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["xs"],
                               theme_module.SPACE["md"], theme_module.SPACE["xs"])
        row.setSpacing(theme_module.SPACE["sm"])

        ollama_label = QLabel(i18n.tr('Ollama 端口'))
        style.set_text_role(ollama_label, "meta")
        lm_label = QLabel(i18n.tr('LM Studio 端口'))
        style.set_text_role(lm_label, "meta")

        row.addWidget(ollama_label, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.ollama_port_box, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(theme_module.SPACE["md"])
        row.addWidget(lm_label, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.lm_studio_port_box, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        return holder

    def _build_privacy_hint(self) -> QWidget:
        """Standing note: Privacy Mode allows loopback only, not every local model.

        Detection probes 127.0.0.1, but a configured LAN address is still local
        for cost and API keys (``is_local_endpoint``) and is blocked here
        (``is_loopback_url``).
        """
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(theme_module.SPACE["md"], 0,
                               theme_module.SPACE["md"], theme_module.SPACE["xs"])
        row.setSpacing(theme_module.SPACE["sm"])
        label = QLabel(i18n.tr(
            '隐私模式只放行本机回环（localhost / 127.0.0.1），局域网地址会被拦截。'))
        label.setObjectName("localPrivacyLoopbackHint")
        style.set_text_role(label, "meta")
        label.setWordWrap(True)
        row.addWidget(label, 1)
        return holder

    def _build_service_block(self, service: local_models.ServiceDetection) -> QWidget:
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                               theme_module.SPACE["sm"], theme_module.SPACE["sm"])
        col.setSpacing(theme_module.SPACE["xs"])

        # Attach before filling: see tests/qt_layout_item_wrapper_test.py.
        head = QHBoxLayout()
        col.addLayout(head)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(theme_module.SPACE["sm"])

        if service.reason_key == "privacy_blocked":
            tone = "attention"
            state_text = i18n.tr('隐私模式已拦截')
        elif service.running and service.models:
            tone = "done"
            state_text = i18n.tr('运行中 · {v0} 个模型', v0=len(service.models))
        elif service.running:
            tone = "attention"
            state_text = i18n.tr('运行中 · 无模型')
        else:
            tone = "idle"
            state_text = i18n.tr('未启动')

        head.addWidget(components.StatusDot(theme_module.STATUS_TONES[tone]), 0,
                       Qt.AlignmentFlag.AlignVCenter)
        name_label = QLabel(service.name)
        style.set_text_role(name_label, "name")
        head.addWidget(name_label, 0, Qt.AlignmentFlag.AlignVCenter)

        endpoint = style.ElideLabel(
            local_models.service_root_url(service.port, service.host),
            mode=Qt.TextElideMode.ElideRight)
        style.set_text_role(endpoint, "meta")
        head.addWidget(endpoint, 1, Qt.AlignmentFlag.AlignVCenter)

        state = QLabel(state_text)
        style.set_text_role(state, "status")
        state.setStyleSheet(
            f"color: {style.text_color(theme_module.STATUS_TONES[tone])};")
        head.addWidget(state, 0, Qt.AlignmentFlag.AlignVCenter)

        if not service.running or not service.models:
            offline_row = QHBoxLayout()
            col.addLayout(offline_row)
            offline_row.setContentsMargins(16, 0, 0, 0)
            offline_row.setSpacing(theme_module.SPACE["sm"])

            reason = QLabel(_service_reason_text(service))
            reason.setObjectName(f"localServiceReason_{service.service_id}")
            style.set_text_role(reason, "meta")
            reason.setWordWrap(True)
            offline_row.addWidget(reason, 1, Qt.AlignmentFlag.AlignVCenter)

            doc_btn = QPushButton(i18n.tr('查看文档'))
            doc_btn.setObjectName(f"localDocLink_{service.service_id}")
            style.set_button(doc_btn, "plain", small=True)
            doc_btn.setIcon(icons.icon("external-link", 13, "accent"))
            doc_btn.setIconSize(QSize(13, 13))
            doc_btn.setToolTip(service.doc_url)
            doc_btn.clicked.connect(lambda _checked=False, u=service.doc_url: self._open_doc(u))
            offline_row.addWidget(doc_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            return holder

        expanded = service.service_id in self._expanded
        visible_models = (service.models if expanded
                          else service.models[:self.COLLAPSE_AFTER])
        for model in visible_models:
            col.addWidget(self._build_model_row(service, model))

        if len(service.models) > self.COLLAPSE_AFTER:
            more_row = QHBoxLayout()
            col.addLayout(more_row)
            more_row.setContentsMargins(16, 0, 0, 0)
            toggle_text = (i18n.tr('收起') if expanded
                           else i18n.tr('展开全部 ({v0})', v0=len(service.models)))
            toggle_btn = QPushButton(toggle_text)
            style.set_button(toggle_btn, "plain", small=True)
            toggle_btn.clicked.connect(
                lambda _checked=False, sid=service.service_id: self._toggle_expand(sid))
            more_row.addWidget(toggle_btn)
            more_row.addStretch(1)

        return holder

    def _build_model_row(
        self,
        service: local_models.ServiceDetection,
        model: local_models.DetectedModel,
    ) -> QWidget:
        holder = QWidget()
        holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(holder)
        row.setContentsMargins(16, 2, 0, 2)
        row.setSpacing(theme_module.SPACE["sm"])

        info = QVBoxLayout()
        row.addLayout(info, 1)
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(2)

        model_label = style.ElideLabel(model.id, mode=Qt.TextElideMode.ElideRight)
        style.set_text_role(model_label, "name")
        model_label.setToolTip(model.id)
        info.addWidget(model_label)

        parts = [_thinking_badge_text(model.thinking)]
        if "image" in model.input_modalities:
            parts.append(i18n.tr('文本 + 视觉'))
        elif "text" in model.input_modalities:
            parts.append(i18n.tr('文本'))
        if model.parameter_size:
            parts.append(model.parameter_size)
        if model.quantization:
            parts.append(model.quantization)
        meta_label = style.ElideLabel(" · ".join(parts), mode=Qt.TextElideMode.ElideRight)
        style.set_text_role(meta_label, "meta")
        info.addWidget(meta_label)

        norm_base = service.base_url.rstrip("/")
        for role, label in self.ROLE_BUTTONS:
            bound = self._active_bindings.get(role) == (norm_base, model.id)
            btn_text = i18n.tr('用于{v0}', v0=i18n.tr(label))
            btn = QPushButton(btn_text)
            btn.setObjectName(f"localAssign_{service.service_id}_{role}")
            btn.setProperty("localModelId", model.id)
            style.set_button(btn, "secondary", small=True)
            if bound:
                btn.setIcon(icons.icon("check", 12, "accent"))
                btn.setIconSize(QSize(12, 12))
            btn.setToolTip(
                i18n.tr('无需密钥，将 {v0} 设为{v1}连接（本地 · 0 费用）',
                        v0=model.id, v1=i18n.tr(label)))
            btn.clicked.connect(
                lambda _checked=False, s=service, mid=model.id, r=role:
                self.assignRequested.emit(s, mid, r))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return holder

    def _render(self) -> None:
        # Preserve persistent controls across FormGroup.clear() by temporarily detaching
        # them only after hiding (satisfies hide-before-detach invariant).
        for persistent in (self.refresh_button, self.ollama_port_box, self.lm_studio_port_box):
            if persistent.parent() is not None and persistent.parent() is not self:
                persistent.hide()
                persistent.setParent(self)
        self.group.clear()
        self.group.add_row(self._build_header())
        self.group.add_row(self._build_ports_row())
        self.group.add_row(self._build_privacy_hint())
        self.refresh_button.show()
        self.ollama_port_box.show()
        self.lm_studio_port_box.show()

        if self._busy:
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                                   theme_module.SPACE["md"], theme_module.SPACE["sm"])
            label = QLabel(i18n.tr('正在检测本机 Ollama 与 LM Studio 服务…'))
            style.set_text_role(label, "meta")
            row.addWidget(label)
            self.group.add_row(holder)
            return

        if not self._results:
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                                   theme_module.SPACE["md"], theme_module.SPACE["sm"])
            label = QLabel(i18n.tr('点「重新检测」扫描本机 Ollama 与 LM Studio 服务及已下载模型（无需 API 密钥）。'))
            style.set_text_role(label, "meta")
            label.setWordWrap(True)
            row.addWidget(label)
            self.group.add_row(holder)
            return

        for service_id in ("ollama", "lm_studio"):
            service = self._results.get(service_id)
            if service is not None:
                self.group.add_row(self._build_service_block(service))
