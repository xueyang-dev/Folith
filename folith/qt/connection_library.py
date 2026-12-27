"""Saved local connections and role selection for the settings window."""
from __future__ import annotations

import uuid
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QHBoxLayout, QLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)
from . import adapter, components, connection_status, i18n, icons, style
from . import theme as theme_module
from folith import model_family
from folith.model_connections import effective_config
from .model_family_hint import ReviewFamilyHint
from .setting_rows import RowPicker, WrappingRow


class ConnectionLibrary(QWidget):
    """设置 · 模型：「连接」列表 + 「用途」分组 + 一个「测试并保存」。

    添加 / 编辑连接在一张单独的面板（:attr:`editor`）里，点「添加连接」或「编辑」才出现；
    页面本身保持很短。编辑面板里的控件仍是设置窗口原来那几个（提供商、模型、密钥、
    地址），测试连接和获取模型走的是与真正翻译相同的路径。
    """

    STATE_TEXT = {"ok": "已连接", "failed": "连接失败", "untested": "未测试",
                  "missing": "未配置完整"}
    STATE_TONE = {"ok": "done", "failed": "error", "untested": "attention",
                  "missing": "attention"}
    #: 窄窗口里连接和模型的名字先省略，但至少留这么宽；思考档位最后才让。
    NAME_ROOM = 96
    ROLES = (("translation", "翻译"), ("reviewer", "审校"), ("auxiliary", "辅助"), ("vision", "视觉"))

    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog
        self.profiles = [dict(p) for p in dialog.config.connections]
        self.roles = dict(dialog.config.connection_roles)
        self.role_models = dict(dialog.config.connection_models)
        self.model_selectors = {}
        self.inherited_models = {}
        self.role_alerts = {}
        self.level_rows = {}
        self.editing = ""
        #: 编辑区里尚未保存的那条连接的 id：多次读取编辑区时保持不变。
        self._pending_id = ""
        #: 编辑区当前这条连接已保存的思考开关；模型不支持该控件时按它原样写回。
        self._thinking_mode = ""
        #: 模型目录声明过的输入模态（#48）：来自「获取可用模型」或正在编辑的
        #: 已保存连接。换提供商即作废——声明是跟着目录走的。
        self._catalog_modalities = {}
        #: 「测试视觉」进行中：按钮去抖。
        self._vision_probe_busy = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xl"])

        # ---- 连接列表 -------------------------------------------------------
        self.add_button = QPushButton(i18n.tr('添加连接'))
        style.set_button(self.add_button, "plain", small=True)
        self.add_button.setIcon(icons.icon("plus", 14, "accent"))
        self.add_button.setIconSize(QSize(14, 14))
        self.add_button.clicked.connect(self.open_editor)
        self.search = QLineEdit()
        self.search.setPlaceholderText(i18n.tr('搜索连接或模型'))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(72)
        self.search.setMaximumWidth(208)
        self.search.setToolTip(self.search.placeholderText())
        self.search.textChanged.connect(self._filter_rows)
        self.count = QLabel()
        style.set_text_role(self.count, "meta")
        self.welcome = style.Surface(elevation="flat")
        layout.addWidget(self.welcome)
        welcome = QHBoxLayout(self.welcome)
        welcome.setSpacing(theme_module.SPACE["md"])
        welcome.addWidget(components.IconBadge("network"))
        welcome.addWidget(components.FormRow(
            i18n.tr("还没有连接"), hint=i18n.tr("点击下方「添加连接」，或直接给本地模型分配用途。")), 1)
        self.list_group = components.FormGroup()
        # 把视口的高度上限传给整组，单条连接时不让标题或行分走剩余空间。
        self.list_group.layout().setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        header = self.list_group.add_header(i18n.tr('连接'), self.count, self.search, self.add_button)
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.list_group.header_label.setWordWrap(False)     # 只有一个词：挤的时候让搜索框让
        self.rows = components.FormGroup()
        self.rows.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        self.list_scroll = QScrollArea()
        self.list_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.list_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setAccessibleName(i18n.tr('连接'))
        self.list_scroll.setWidget(self.rows)
        self.list_scroll.viewport().setAutoFillBackground(False)
        self.rows.setAutoFillBackground(False)
        self.list_scroll.verticalScrollBar().setSingleStep(18)
        self.list_group.add_row(self.list_scroll, line=False)
        layout.addWidget(self.list_group, 1)

        # ---- 用途：翻译 / 审校 / 视觉，各选一个已保存的连接和它的模型 ----------------
        dialog._vision_view = adapter.vision_connection_view()
        dialog.vision_connection_box = RowPicker(floor=self.NAME_ROOM)
        self.selectors = {}
        #: #540 PR-2：每个用途一个「思考强度」下拉，选项来自该模型的目录。
        self.level_selectors: dict[str, "object"] = {}
        #: 翻译 / 审校行：所选模型不匹配该角色时显示一行警告（#258）。保存仍然允许。
        self.capability_warnings: dict[str, components.StatusLabel] = {}
        self.role_group = components.FormGroup(i18n.tr('用途'))
        for role, label in self.ROLES:
            box = dialog.vision_connection_box if role == "vision" else RowPicker(floor=self.NAME_ROOM)
            box.setAccessibleName(i18n.tr(connection_status.ROLE_LABELS[role]))
            box.currentIndexChanged.connect(lambda _i, r=role: self.select(r))
            model_box = self.make_model_selector(role)
            level_box = self.make_level_selector(role)
            if role != "vision":
                self.selectors[role] = box
            self.role_group.add_row(
                self._role_row(role, i18n.tr(label), box, model_box, level_box))
        layout.addWidget(self.role_group)

        # ---- 本地模型：自动检测 Ollama / LM Studio，指派给翻译 / 审校 / 辅助（#489）----
        from .local_models_panel import LocalModelsPanel
        self.local_models_panel = LocalModelsPanel(dialog.runner, self)
        self.local_models_panel.assignRequested.connect(self.assign_local_model)
        layout.addWidget(self.local_models_panel)
        layout.addStretch(1)
        # 「测试并保存」由对话框固定在滚动区之外（#517），不放在这一页里。

        self._build_editor()
        self.refresh()
        self.reset()
        self._prefill_from_config()

    def _role_row(self, role, title, *controls):
        """一个用途：右边依次是连接、模型、思考强度；提醒写在这一行下面，隐藏时不占高度。"""
        holder = QWidget()
        holder.setObjectName("groupRow")
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        grid = QGridLayout()
        column.addLayout(grid)
        sp = theme_module.SPACE
        grid.setContentsMargins(0, sp["sm"], 0, sp["sm"])
        grid.setHorizontalSpacing(sp["sm"])
        grid.setVerticalSpacing(sp["sm"])
        name = QLabel(title)
        name.setObjectName("rowTitle")
        name.setWordWrap(True)
        label = QHBoxLayout()
        grid.addLayout(label, 1, 0)
        symbol = {"translation": "translate", "reviewer": "review",
                  "auxiliary": "sparkles", "vision": "image"}[role]
        icon = icons.IconLabel(symbol, 16, "accent")
        icon.setFixedWidth(theme_module.CONTROL["md"])
        label.addWidget(icon)
        alert = QToolButton()
        alert.setObjectName("iconButton")
        alert.setIconSize(QSize(16, 16))
        alert.setCursor(Qt.CursorShape.PointingHandCursor)
        alert.clicked.connect(lambda _checked=False: self.open_editor(
            self.roles.get(role) or self.roles.get("translation")))
        alert.hide()
        label.addWidget(alert)
        self.role_alerts[role] = (icon, alert)
        label.addWidget(name, 1)
        headings = (i18n.tr("连接"), i18n.tr("模型"), i18n.tr("思考强度"))
        for col, (box, heading) in enumerate(zip(controls, headings), 1):
            if role == "translation":
                label = QLabel(heading)
                label.setObjectName("rowHint")
                label.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter)
                label.setWordWrap(True)
                label.setBuddy(box)
                grid.addWidget(label, 0, col)
            box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            grid.addWidget(box, 1, col)
        level_caption = QLabel(headings[-1])
        level_caption.setObjectName("rowHint")
        level_caption.setWordWrap(True)
        level_caption.setBuddy(controls[-1])
        level_caption.hide()
        grid.addWidget(level_caption, 2, 0)
        self.level_rows[role] = (grid, level_caption)
        if role != "translation":
            inherited = style.ElideLabel("", mode=Qt.TextElideMode.ElideMiddle)
            inherited.setTextFormat(Qt.TextFormat.PlainText)
            inherited.setObjectName("rowHint")
            inherited.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter)
            inset = RowPicker.ARROW + RowPicker.GAP
            rtl = self.isRightToLeft()
            inherited.setContentsMargins(inset if rtl else 0, 0, 0 if rtl else inset, 0)
            inherited.hide()
            grid.addWidget(inherited, 1, 2)
            self.inherited_models[role] = inherited
        notes = []
        if role == "vision":
            # #48 / #258：所选视觉模型的能力提示——OCR 专用、仅文本或未知，如实显示。
            self.vision_modality_hint = components.StatusLabel("", "idle", wrap=True)
            notes.append(self.vision_modality_hint)
        else:
            self.capability_warnings[role] = components.StatusLabel("", "attention", wrap=True)
            notes.append(self.capability_warnings[role])
        if role == "reviewer":
            # #473: a same-family reviewer is a courtesy warning, not a gate.
            self.review_family_hint = ReviewFamilyHint()
            notes.append(self.review_family_hint)
        for note in notes:
            note.dot.hide()
            note.setVisible(False)
            note.setContentsMargins(0, 0, 0, theme_module.SPACE["sm"])
            column.addWidget(note)
        return holder

    # ---- 添加 / 编辑连接的面板 ------------------------------------------------------
    def _build_editor(self):
        from .dialogs import _scroll_page, _setting_row
        width = 300
        dialog = self.dialog
        from .dialog_fit import FittedDialog
        self.editor = FittedDialog(dialog)
        self.editor.setObjectName("connectionEditor")
        self.editor.setWindowTitle(i18n.tr('添加连接'))
        self.editor.setModal(True)
        self.editor.setMinimumSize(560, 360)
        self.editor.resize(620, dialog.height())
        shell = QVBoxLayout(self.editor)
        shell.setContentsMargins(20, 16, 20, 16)
        shell.setSpacing(theme_module.SPACE["md"])
        self.editor_title = QLabel(i18n.tr('添加连接'))
        style.set_text_role(self.editor_title, "card-title")
        shell.addWidget(self.editor_title)
        form = QWidget()
        body = QVBoxLayout(form)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme_module.SPACE["sm"])
        self.editor_scroll = _scroll_page(form)
        shell.addWidget(self.editor_scroll, 1)
        self.kind = style.SegmentedControl([
            ("catalog", i18n.tr('模型提供商')), ("custom", i18n.tr('自定义 API'))])
        self.kind.set_value("catalog")
        self.kind.changed.connect(self.change_kind)
        body.addWidget(self.kind, 0, Qt.AlignmentFlag.AlignLeft)

        fields = components.FormGroup()
        self.provider_row = _setting_row(i18n.tr('提供商'), dialog.provider_box)
        dialog.provider_box.setFixedWidth(width)
        self.provider_id = QLineEdit()
        self.provider_id.setFixedWidth(width)
        self.id_row = _setting_row(i18n.tr('提供商 ID'), self.provider_id)
        self.name = QLineEdit()
        self.name.setFixedWidth(width)
        self.name.setPlaceholderText(i18n.tr('留空则用提供商名'))
        dialog.key_edit.setPlaceholderText(i18n.tr('留空则用环境变量'))
        dialog.key_field.setFixedWidth(width)
        dialog.base_edit.setFixedWidth(width)
        dialog.base_edit.setPlaceholderText("http(s)://…/v1")
        self.address_row = _setting_row(i18n.tr('API 地址'), dialog.base_edit)
        self.may_forward = QCheckBox(i18n.tr('本机网关 · 转发到云端'))
        # macOS 给复选框留了一圈看不见的边：按控件自己的宽度排，末尾的字才不会被切掉。
        self.may_forward.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect, True)
        self.may_forward.setToolTip(i18n.tr(
            '本机网关可能把请求转发到云端模型；标记后按联网处理，隐私模式会拦截。'))
        self.may_forward_row = _setting_row(i18n.tr('联网标记'), self.may_forward)
        self.protocol = style.ComboBox()
        self.protocol.setFixedWidth(width)
        self.protocol.addItem("OpenAI Chat Completions", "openai_compat")
        self.protocol_row = _setting_row(i18n.tr('API 协议'), self.protocol)
        self.id_error = components.FieldError(self.provider_id)
        self.address_error = components.FieldError(dialog.base_edit)
        self.key_error = components.FieldError(dialog.key_edit)
        key_row = _setting_row(i18n.tr('API 密钥'), dialog.key_field)
        errors = {self.id_row: self.id_error, self.address_row: self.address_error,
                  key_row: self.key_error}
        for row in (self.provider_row, self.id_row, _setting_row(i18n.tr('名称'), self.name),
                    key_row,
                    self.address_row, self.may_forward_row, self.protocol_row):
            fields.add_row(row)
            if row in errors:
                error = errors[row]
                error.setFixedWidth(width)
                fields.add_row(error, line=False)
                fields.layout().setAlignment(error, Qt.AlignmentFlag.AlignTrailing)
        body.addWidget(fields)
        self.custom_settings = QPushButton(i18n.tr('使用其他 API 地址'))
        self.custom_settings.setCheckable(True)
        style.set_button(self.custom_settings, "plain", small=True)
        self.custom_settings.toggled.connect(self.address_error.clear)
        self.custom_settings.toggled.connect(lambda on: self.address_row.setVisible(
            on or self.kind.value() == "custom"))
        body.addWidget(self.custom_settings, 0, Qt.AlignmentFlag.AlignLeft)

        # 模型目录：一列模型，选中的就是这个连接的默认模型；「获取可用模型」整列替换。
        # 每个模型后面跟输入类型（文本 / 文本 + 视觉 / 未知，#48）：服务商目录声明过的
        # 标来源；没声明的显式「未知」，可点「测试视觉」花一次小图请求实测。
        models_head = QHBoxLayout()
        body.addLayout(models_head)
        models_label = QLabel(i18n.tr('模型与输入类型'))
        models_label.setWordWrap(True)
        models_label.setObjectName("groupHeader")
        models_head.addWidget(models_label, 1)
        style.set_button(dialog.fetch_button, "plain", small=True)
        models_head.addWidget(dialog.fetch_button)
        self.vision_probe_button = QPushButton(i18n.tr('测试视觉'))
        style.set_button(self.vision_probe_button, "plain", small=True)
        self.vision_probe_button.setToolTip(
            i18n.tr('给选中模型发一张极小的纯色方块图，实测它能否接收图像输入。'
                    '这是一次付费请求，只在这里点击时才会发送。'))
        self.vision_probe_button.setEnabled(False)
        self.vision_probe_button.clicked.connect(self._test_vision)
        models_head.addWidget(self.vision_probe_button)
        self.model_list = QListWidget()
        self.model_list.setObjectName("modelCatalog")
        self.model_list.setMinimumHeight(132)
        self.model_list.currentItemChanged.connect(self._pick_model)
        manual = QHBoxLayout()
        body.addLayout(manual)
        self.models = QLineEdit()
        self.models.setPlaceholderText(i18n.tr('手动添加模型（多个用逗号分隔）'))
        self.models.setToolTip(dialog.config.provider_hint(dialog.provider_box.currentText()))
        self.models.returnPressed.connect(self.add_model)
        add = QPushButton(i18n.tr('添加'))
        style.set_button(add, "secondary", small=True)
        add.clicked.connect(self.add_model)
        manual.addWidget(self.models, 1)
        manual.addWidget(add)
        self.model_error = components.FieldError(self.models)
        body.addWidget(self.model_error)
        body.addWidget(self.model_list)
        dialog.model_box.currentTextChanged.connect(self.model_error.clear)
        # #540 PR-2：推理强度 / 思考两行已移到「用途」区的思考强度列；连接只管地址/密钥/模型。
        dialog.model_box.setParent(self.editor)
        dialog.model_box.hide()          # 数据模型：列表里看到的就是它的条目
        model = dialog.model_box.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(lambda *_a: self._sync_model_list())
        dialog.model_box.currentTextChanged.connect(lambda _t: self._sync_model_list())
        # 换提供商（含目录↔自定义切换）后，上一家目录声明过的输入模态不再可信。
        dialog.provider_box.currentTextChanged.connect(self._provider_changed)
        # 密钥/地址变了，探测缓存的指纹就换了：标签要跟着回到真实的「未知」。
        dialog.key_edit.textChanged.connect(lambda _t: self._sync_model_list())
        dialog.base_edit.textChanged.connect(lambda _t: self._sync_model_list())
        dialog.test_button.setParent(self.editor)
        dialog.test_button.hide()
        body.addWidget(dialog.test_label)

        footer = QHBoxLayout()
        footer.setSpacing(theme_module.SPACE["sm"])
        shell.addLayout(footer)
        footer.addStretch(1)
        cancel = QPushButton(i18n.tr('取消'))
        style.set_button(cancel, large=True)
        cancel.clicked.connect(self.close_editor)
        self.cancel_button = cancel
        self.force_save_button = QPushButton(i18n.tr('仍然保存'))
        style.set_button(self.force_save_button, "secondary", large=True)
        self.force_save_button.setVisible(False)
        self.force_save_button.clicked.connect(lambda: self.save() and self.close_editor())
        self.save_button = QPushButton(i18n.tr('测试并添加'))
        style.set_button(self.save_button, "primary", large=True)
        self.save_button.clicked.connect(self.test_and_save)
        footer.addWidget(cancel)
        footer.addWidget(self.force_save_button)
        footer.addWidget(self.save_button)

    # ---- 模型输入类型（#48）--------------------------------------------------------
    #: kind → 列表里跟在模型名后面的短语。未知是显式状态，不是省略。
    INPUT_LABELS = {"text": '文本', "text+image": '文本 + 视觉', "unknown": '未知'}

    def set_fetched_modalities(self, modalities: dict) -> None:
        """「获取可用模型」成功后，记下目录声明过的输入模态并刷新列表。"""
        self._catalog_modalities = {str(k): [str(m) for m in (v or [])]
                                    for k, v in (modalities or {}).items()}
        self._sync_model_list()

    def _editor_identity(self) -> tuple[str, str, str]:
        """编辑区当前的 provider / key / 地址（密钥含环境变量回退，与测试连接一致）。"""
        from folith.model_connections import environment_key
        provider = self.dialog.provider_box.currentText().strip()
        key = self.dialog.key_edit.text().strip() or environment_key(provider)
        return provider, key, self.dialog.base_edit.text().strip()

    def _model_input_view(self, name: str) -> dict:
        """一个模型的输入类型：目录声明优先，其次本机实测缓存，否则显式未知。

        不查任何内置模型清单——两处来源都是用户自己拿到的证据（拉过目录 / 点过
        测试），没有就如实显示「未知」。
        """
        declared = self._catalog_modalities.get(name)
        if declared is not None:
            return {"kind": "text+image" if "image" in declared else "text",
                    "source": "provider", "at": "", "message": ""}
        provider, key, base = self._editor_identity()
        probe = connection_status.vision_probe_result(provider, name, base, key)
        if probe:
            return {"kind": "text+image" if probe["ok"] else "text",
                    "source": "probe", "at": probe["at"], "message": probe["message"]}
        return {"kind": "unknown", "source": "", "at": "", "message": ""}

    def _input_tooltip(self, view: dict) -> str:
        if view["source"] == "provider":
            return i18n.tr('输入类型：{v0}（服务商模型目录声明）',
                           v0=i18n.tr(self.INPUT_LABELS[view["kind"]]))
        if view["source"] == "probe":
            stamp = view["at"].replace("T", " ")[:16]
            return i18n.tr('输入类型：{v0}（「测试视觉」实测 {v1}）',
                           v0=i18n.tr(self.INPUT_LABELS[view["kind"]]), v1=stamp)
        return i18n.tr('输入类型未知：服务商目录没有声明。可点「测试视觉」实测（一次小图请求）。')

    def _provider_changed(self, _text) -> None:
        """换了提供商：上一家目录声明过的输入模态不再可信，清掉重画。"""
        self._clear_errors()
        self._catalog_modalities = {}
        # 本地网关不校验密钥：占位提示不能还写着「留空则用环境变量」。
        provider = self.dialog.provider_box.currentText().strip()
        self.models.setToolTip(self.dialog.config.provider_hint(provider))
        self.dialog.key_edit.setPlaceholderText(
            i18n.tr('可选（本地网关不校验密钥）') if provider == "Local Gateway"
            else i18n.tr('留空则用环境变量'))
        self._sync_model_list()

    def _pick_model(self, current, _previous) -> None:
        if current is None:
            self.vision_probe_button.setEnabled(False)
            return
        name = str(current.data(Qt.ItemDataRole.UserRole) or "")
        if name and self.dialog.model_box.currentText() != name:
            self.dialog.model_box.setCurrentText(name)
        self.vision_probe_button.setEnabled(not self._vision_probe_busy)

    def _test_vision(self) -> None:
        """对列表里选中的模型发一次极小图像请求（用户点按钮才会发生，#48）。"""
        from .dialogs import _set_status
        item = self.model_list.currentItem()
        model = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if not model:
            return
        provider, key, base = self._editor_identity()
        self._vision_probe_busy = True
        self.vision_probe_button.setEnabled(False)
        _set_status(self.dialog.test_label, i18n.tr('正在测试图像输入…'))

        def done(result) -> None:
            ok, message = result
            self._vision_probe_busy = False
            self.vision_probe_button.setEnabled(True)
            connection_status.record_vision_probe(provider, model, base, key,
                                                  bool(ok), str(message))
            _set_status(self.dialog.test_label, str(message), "ok" if ok else "danger")
            self._sync_model_list()
            self._update_vision_hint()

        def failed(message, _detail) -> None:
            self._vision_probe_busy = False
            self.vision_probe_button.setEnabled(True)
            _set_status(self.dialog.test_label, i18n.tr('图像测试失败：{v0}', v0=message), "danger")

        self.dialog.runner.submit(adapter.test_vision_model, provider, key, model, base,
                                  on_done=done, on_error=failed, label="test-vision-input")

    def _sync_model_list(self):
        box = self.dialog.model_box
        items = [box.itemText(i) for i in range(box.count())]
        current = box.currentText().strip()
        if current and current not in items:
            items.append(current)
        self.model_list.setVisible(bool(items))
        self.model_list.blockSignals(True)
        self.model_list.clear()
        for name in items:
            view = self._model_input_view(name)
            # 显示文本带输入类型，但选中回写用 UserRole 里的纯模型名：
            # model_box 的条目永远是干净的名字。
            item = QListWidgetItem(f"{name} · {i18n.tr(self.INPUT_LABELS[view['kind']])}")
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(self._input_tooltip(view))
            self.model_list.addItem(item)
            if name == current:
                # 选中的就是默认模型：前面一个强调色对勾（画布上的单选点）。
                item.setIcon(icons.icon("check", 14, "accent"))
                item.setToolTip(i18n.tr('默认模型') + "\n" + item.toolTip())
                self.model_list.setCurrentItem(item)
        self.model_list.blockSignals(False)
        self.vision_probe_button.setEnabled(
            self.model_list.currentItem() is not None and not self._vision_probe_busy)

    def open_editor(self, key="", *, repair=None):
        self.editor_scroll.verticalScrollBar().setValue(0)
        if key:
            self.edit(key)
        else:
            self.reset()
            if repair:
                self._prefill_from_config()
        self._sync_model_list()
        self.force_save_button.setVisible(False)
        from .dialogs import _set_status
        _set_status(self.dialog.test_label, "")
        from . import bootstrap
        if not bootstrap.automation():
            self.editor.open()
        if repair:
            field, reason = repair
            if field == "base_url":
                self._report_error(self.address_error, i18n.tr_dynamic(reason))
            elif field == "model":
                self._report_error(self.model_error, i18n.tr_dynamic(reason))
            elif field == "api_key":
                self._report_error(self.key_error, i18n.tr_dynamic(reason))
            else:
                self.dialog.provider_box.setFocus()

    def embed_editor(self):
        """首次引导：面板不弹出，直接作为页面的一部分（没有标题和「取消」）。"""
        self._embedded = True
        self.editor.setWindowFlags(Qt.WindowType.Widget)
        # The welcome page already provides the top and bottom page insets.
        self.editor.layout().setContentsMargins(20, theme_module.SPACE["sm"],
                                                20, theme_module.SPACE["sm"])
        self.editor_title.hide()
        self.cancel_button.hide()
        # 屏幕矮、要滚动时，看得出下面还有。
        self.editor_fade = components.scroll_fade(self.editor_scroll)
        self.editor.show()

    def close_editor(self):
        if not getattr(self, "_embedded", False):
            self.editor.close()
        self.reset()

    def test_and_save(self):
        from .dialogs import _set_status, connection_error_text
        _set_status(self.dialog.test_label, "")
        self.force_save_button.hide()
        if not self.dialog.model_box.currentText().strip() and self.models.text().strip():
            self.add_model()
        if self._editor_profile() is None:
            return
        config = self.dialog._editor_config()
        self.save_button.setEnabled(False)
        _set_status(self.dialog.test_label, i18n.tr('正在测试连接…'))

        def done(result):
            ok, message = result
            self.save_button.setEnabled(True)
            self.dialog.test_label.setVisible(True)
            if ok and self.save():
                self.close_editor()
                return
            _set_status(self.dialog.test_label, i18n.tr('连接失败，未保存：{v0}', v0=connection_error_text(message)), "danger")
            self.force_save_button.setVisible(True)

        def failed(message, _detail):
            self.save_button.setEnabled(True)
            self.dialog.test_label.setVisible(True)
            _set_status(self.dialog.test_label, i18n.tr('连接失败，未保存：{v0}', v0=connection_error_text(message)), "danger")
            self.force_save_button.setVisible(True)

        self.dialog.runner.submit(adapter.test_connection, config, on_done=done,
                                  on_error=failed, label="test-new-connection")

    def _prefill_from_config(self):
        """还没有翻译连接时，编辑区先填上已有的设置（例如只填了密钥、还没选模型）。

        否则旧配置里的提供商、密钥和地址在新界面上看不到，一保存就丢了。
        """
        config = self.dialog.config
        if self.roles.get("translation") or not config.provider:
            return
        custom = config.provider == "自定义中转站"
        self.kind.set_value("custom" if custom else "catalog")
        self.change_kind("custom" if custom else "catalog")
        self.dialog.provider_box.setCurrentText(config.provider)
        if config.model:
            self.dialog.model_box.setCurrentText(config.model)
        self.dialog.key_edit.setText(config.api_key)
        self.dialog.base_edit.setText(config.base_url)
        self.custom_settings.setChecked(bool(config.base_url))

    def _clear_errors(self):
        self.key_error.clear()
        self.id_error.clear()
        self.address_error.clear()
        self.model_error.clear()

    def change_kind(self, kind):
        self._clear_errors()
        custom = kind == "custom"
        self.id_row.setVisible(custom)
        self.protocol_row.setVisible(custom)
        self.provider_row.setVisible(not custom)
        custom_index = self.dialog.provider_box.findText("自定义中转站")
        if custom_index >= 0:
            self.dialog.provider_box.model().item(custom_index).setEnabled(custom)
        self.custom_settings.setVisible(not custom)
        self.address_row.setVisible(custom or self.custom_settings.isChecked())
        if custom:
            self.dialog.provider_box.setCurrentText("自定义中转站")
        elif self.dialog.provider_box.currentText() == "自定义中转站":
            self.dialog.provider_box.setCurrentIndex(0)

    def reset(self):
        self.editing = ""
        self._pending_id = ""
        self._thinking_mode = ""
        self._catalog_modalities = {}
        self.dialog.thinking_box.setCurrentIndex(0)
        self.editor_title.setText(i18n.tr('添加连接'))
        self.save_button.setText(i18n.tr('测试并添加'))
        self.name.clear()
        self.provider_id.clear()
        self.models.clear()
        self.dialog.key_edit.clear()
        self.dialog.base_edit.clear()
        self.may_forward.setChecked(False)
        self.kind.set_value("catalog")
        self.custom_settings.setChecked(False)
        self.change_kind("catalog")

    def refresh(self):
        self.welcome.setVisible(not self.profiles)
        self.list_group.setVisible(bool(self.profiles))
        self.role_group.setVisible(bool(self.profiles))
        self.rows.clear()
        self._entries = []
        for profile in self.profiles:
            row = self.rows.add_row(self._connection_row(profile))
            words = [profile["name"], profile["provider"], profile["model"],
                     *profile.get("models", [])]
            self._entries.append((row, " ".join(words).casefold()))
        self.empty = QLabel()
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(48)
        style.set_text_role(self.empty, "meta")
        self.rows.add_row(self.empty)
        # 按完整列表决定视口上限，搜索时不要让下方控件随结果数上下移动。
        self._filter_rows("")
        self._fit_list()
        if self.search.text():
            self._filter_rows(self.search.text())
        for role, box in self.selectors.items():
            self.fill_selector(box, role)
        if hasattr(self.dialog, "vision_connection_box"):
            self.fill_selector(self.dialog.vision_connection_box, "vision")
        if hasattr(self, "local_models_panel"):
            self.local_models_panel.set_active_bindings(
                self.profiles, self.roles, self.role_models)
        # C-45: keep the pinned footer button in sync after save/delete/refresh,
        # without waiting for a page switch.
        if hasattr(self.dialog, "sync_models_primary_button"):
            self.dialog.sync_models_primary_button()

    def assign_local_model(self, service, model_id: str, role: str) -> bool:
        """One-click create/reuse a local connection and assign *role* (#489)."""
        from folith import local_models

        old_profiles = list(self.profiles)
        old_roles = dict(self.roles)
        old_models = dict(self.role_models)
        try:
            profiles, roles, role_models, _profile = local_models.assign_local_model_role(
                self.profiles, self.roles, self.role_models, service, model_id, role)
        except ValueError as exc:
            self.local_models_panel.show_feedback(str(exc), "error")
            return False
        self.profiles = profiles
        self.roles = roles
        self.role_models = role_models
        if self.persist():
            self.refresh()
            role_label = dict(self.ROLES).get(role, role)
            self.local_models_panel.show_feedback(
                i18n.tr('已将 {v0} 设为{v1}连接（本地 · 0 费用）',
                        v0=model_id, v1=i18n.tr(role_label)),
                "done",
            )
            return True
        self.profiles = old_profiles
        self.roles = old_roles
        self.role_models = old_models
        return False

    def _fit_list(self):
        """列表最高到写全所有连接；按完整列表算，搜索时下面的控件不上下移动。"""
        gap = self.rows.layout().spacing()
        height = max(52, sum(row.settled_height() + gap for row, _words in self._entries) - gap)
        self.list_scroll.setMinimumHeight(min(144, height))
        self.list_scroll.setMaximumHeight(height)

    def _filter_rows(self, text):
        needle = text.strip().casefold()
        shown = 0
        for row, words in self._entries:
            matches = needle in words
            row.setVisible(matches)
            shown += int(matches)
        total = len(self._entries)
        self.count.setText(f"{shown} / {total}" if needle else str(total))
        self.search.setVisible(total > 1 or bool(needle))
        self.count.setVisible(total > 1 or bool(needle))
        self.empty.setText(i18n.tr('没有匹配的连接。'))
        self.empty.setVisible(not shown)
        self.list_scroll.verticalScrollBar().setValue(0)

    def _connection_row(self, p):
        """连接行：名称和模型摘要上下两行，右边是状态和「⋯」。"""
        cfg = effective_config(self.dialog.config, [p], {"translation": p["id"]})
        cfg.model = p["model"]
        status = connection_status.status("translation", cfg)
        tone = self.STATE_TONE.get(status["state"], "idle")
        holder = WrappingRow()
        holder.setObjectName("groupRow")
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, theme_module.SPACE["sm"], 0, theme_module.SPACE["sm"])
        row.setSpacing(theme_module.SPACE["md"])
        from folith import local_models
        local = local_models.is_local_connection(p.get("provider", ""), p.get("base_url", ""))
        symbol = "network" if local else "code" if p.get("custom") else "globe"
        row.addWidget(components.IconBadge(symbol, "info" if local else "accent",
                                           size=32, icon_size=17))
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        copy = QVBoxLayout()
        row.addLayout(copy, 1)
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(theme_module.SPACE["xxs"])
        head = QHBoxLayout()
        copy.addLayout(head)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(theme_module.SPACE["sm"])
        name = style.PreferredElideLabel(p["name"])
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.set_elide_mode(Qt.TextElideMode.ElideMiddle)
        name.setObjectName("rowTitle")
        head.addWidget(name, 0, Qt.AlignmentFlag.AlignVCenter)
        from folith.model_connections import connection_may_forward
        if connection_may_forward(p):
            head.addWidget(style.Chip(i18n.tr('本机网关 · 转发到云端'), "attention"), 0,
                           Qt.AlignmentFlag.AlignVCenter)
        elif p.get("custom"):
            head.addWidget(style.Chip(i18n.tr('自定义'), "muted"), 0,
                           Qt.AlignmentFlag.AlignVCenter)
        elif local:
            head.addWidget(style.Chip(i18n.tr('本地 · 0 费用'), "muted"), 0,
                           Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        models = list(dict.fromkeys([p["model"], *p.get("models", [])]))
        provider = i18n.tr('OpenAI 兼容') if p.get("custom") else i18n.tr_dynamic(p["provider"])
        detail = f"{provider} · {p['model']}"
        if len(models) > 1:
            detail = i18n.tr('{v0} 等 {v1} 个模型', v0=detail, v1=len(models))
        # #540 PR-2：连接行摘要带这条连接默认模型的思考档位；不认识的模型不写。
        from folith.engine import effort_settings
        level_labels = [i18n.tr(label) for _key, label in
                        effort_settings.choices(p["provider"], p["model"])[1:]]
        if level_labels:
            detail += " · " + i18n.tr('思考：{v0}', v0=" / ".join(level_labels))
        meta = components.RowLabel(detail)
        meta.setObjectName("connectionSummary")
        meta.setTextFormat(Qt.TextFormat.PlainText)
        meta.setWordWrap(True)
        meta.setToolTip(detail)
        style.set_text_role(meta, "meta")
        copy.addWidget(meta)
        state = components.StatusLabel(i18n.tr(self.STATE_TEXT.get(status["state"], "")), tone)
        state.label.setMinimumWidth(state.label.sizeHint().width())
        state.setToolTip(i18n.tr_dynamic(status["message"]))
        row.addWidget(state, 0, Qt.AlignmentFlag.AlignVCenter)
        # 编辑 / 删除收进「⋯」：一行里不再摆两个整按钮（#517）。
        actions = QToolButton()
        actions.setObjectName("iconButton")   # 与行内图标按钮同款：无边框，且 QSS 去掉菜单箭头
        actions.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        actions.setIcon(icons.icon("more", 16, "text-secondary"))
        actions.setIconSize(QSize(16, 16))
        actions.setCursor(Qt.CursorShape.PointingHandCursor)
        actions.setAccessibleName(i18n.tr('{v0} 的更多操作', v0=p["name"]))
        actions.setToolTip(i18n.tr('连接操作'))
        actions.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(actions)
        menu.addAction(i18n.tr('编辑'),
                       lambda _checked=False, key=p["id"]: self.open_editor(key))
        remove_action = menu.addAction(i18n.tr('删除'))
        remove_action.triggered.connect(
            lambda _checked=False, key=p["id"], name=p["name"]: self.confirm_delete(key, name))
        actions.setMenu(menu)
        row.addWidget(actions, 0, Qt.AlignmentFlag.AlignVCenter)
        holder.heightChanged.connect(self._fit_list)
        return holder

    def fill_selector(self, box, role):
        box.blockSignals(True)
        box.clear()
        box.addItem(i18n.tr('选择连接') if role == "translation" else i18n.tr('跟随翻译'), "")
        for profile in self.profiles:
            if role == "vision" and profile["provider"] not in adapter.vision_providers():
                continue
            box.addItem(profile["name"], profile["id"])
        index = box.findData(self.roles.get(role, ""))
        box.setCurrentIndex(max(0, index))
        box.blockSignals(False)
        selected_id = str(box.currentData() or "")
        if selected_id or role != "auxiliary" or role in self.roles:
            self.roles[role] = selected_id
        self.update_model_selector(role)

    def make_level_selector(self, role):
        box = RowPicker(maximum=300)
        box.setAccessibleName(i18n.tr('{v0}的思考强度', v0=i18n.tr(connection_status.ROLE_LABELS[role])))
        box.currentIndexChanged.connect(lambda _i, r=role: self._set_level(r, box))
        self.level_selectors[role] = box
        return box

    def _set_level(self, role, box):
        value = str(box.currentData() or "")
        self.dialog.config.connection_levels[role] = value
        self._fit_level(role)
        if role == "translation":
            for other in self.inherited_models:
                self.update_level_selector(other)

    def _level_provider_model(self, role):
        profile = next((p for p in self.profiles if p["id"] == self.roles.get(role)), None)
        from folith.engine import effort_settings
        if profile is None and role in (*effort_settings.INHERITING_ROLES, "auxiliary"):
            # No dedicated connection: the inherited level is expressed with
            # the translation model's own catalogue (U-11).
            profile = next((p for p in self.profiles
                            if p["id"] == self.roles.get("translation")), None)
            return ((profile or {}).get("provider", ""),
                    self.role_models.get("translation") or (profile or {}).get("model", ""))
        if profile is None:
            return "", ""
        return profile.get("provider", ""), self.role_models.get(role, "") or profile.get("model", "")

    def update_level_selector(self, role):
        from folith.engine import effort_settings

        box = self.level_selectors.get(role)
        if box is None:
            return
        provider, model = self._level_provider_model(role)
        current = str(self.dialog.config.connection_levels.get(role) or "")
        choices = effort_settings.choices(provider, model)
        box.blockSignals(True)
        box.clear()
        # 没有显式选择时沿用翻译行：显示继承来的实际档位并标注出处（U-11）。
        inherited = ""
        if not current and role in (*effort_settings.INHERITING_ROLES, "auxiliary"):
            inherited = effort_settings.effective_level(
                self.dialog.config.connection_levels, role) or "service_default"
        for key, label in choices:
            text = i18n.tr('旧设置：{v0}', v0=label) if effort_settings.is_legacy(key, provider, model) \
                else i18n.tr(label)
            if inherited and key == inherited:
                text = i18n.tr('{v0}（和翻译一样）', v0=text)
            box.addItem(text, key)
        index = box.findData(inherited or current)
        box.setCurrentIndex(index if index >= 0 else 0)
        box.blockSignals(False)
        box.setEnabled(bool(model))
        profile = next((p for p in self.profiles if p["id"] == self.roles.get(role)), None)
        thinking_state = ((profile or {}).get("model_thinking") or {}).get(model, "")
        if not model or not effort_settings.choices(provider, model)[1:]:
            # #540 C-21：目录里没有这个模型 → 灰字「服务默认」不可选 + 专门说明。
            box.setEnabled(False)
            box.setToolTip(i18n.tr('这个模型没有已验证的思考档位'))
        elif thinking_state == "unknown":
            box.setToolTip(i18n.tr('思考能力未知：本地服务未声明该模型是否支持思考开关。'))
        elif effort_settings.cannot_switch(provider, model):
            box.setToolTip(i18n.tr('这个模型无法关闭思考；可在这里调整推理强度。'))
        else:
            box.setToolTip(i18n.tr('只列这个模型已验证的思考档位。'))
        # A disabled inherited default adds no choice. Keep overrides and
        # adjustable reasoning levels visible even on a shared connection.
        box.setVisible(bool(profile or current or box.isEnabled() or role == "translation"))

        box.setProperty("levelHint", box.toolTip())
        self._fit_level(role)

    def _fit_level(self, role):
        """Give long inherited reasoning labels a separate line in the role row."""
        box = self.level_selectors[role]
        grid, caption = self.level_rows[role]
        separate = not box.isHidden() and box.sizeHint().width() > 2 * self.NAME_ROOM
        caption.setVisible(separate)
        box.setToolTip("\n".join(filter(None, (box.currentText(), box.property("levelHint")))))
        weights = (26, 37, 37, 0) if separate else (18, 23, 23, 36)
        for index, weight in enumerate(weights):
            grid.setColumnStretch(index, weight)
        if role == "translation":
            grid.itemAtPosition(0, 3).widget().setVisible(not separate)
        row = 2 if separate else 1
        if grid.getItemPosition(grid.indexOf(box))[0] != row:
            grid.removeWidget(box)
            grid.addWidget(box, row, 1 if separate else 3, 1, 3 if separate else 1)
        policy = QSizePolicy.Policy.Preferred if separate else QSizePolicy.Policy.Minimum
        box.setSizePolicy(policy, QSizePolicy.Policy.Fixed)

    def make_model_selector(self, role):
        box = RowPicker(floor=self.NAME_ROOM)
        box.setAccessibleName(i18n.tr(connection_status.ROLE_LABELS[role]))
        box.currentTextChanged.connect(lambda value: self._model_changed(role, value))
        if role == "vision":
            # 换的不只是连接（select）时，模型本身变了也要重看输入类型。
            box.currentTextChanged.connect(lambda _v: self._update_vision_hint())
        # #258：换模型时刷新该用途的能力警告（视觉由 _update_vision_hint 处理）。
        box.currentTextChanged.connect(lambda _v, r=role: self._update_capability_warning(r))
        box.currentTextChanged.connect(lambda _v: self._update_review_family_hint())
        self.model_selectors[role] = box
        return box

    def _model_changed(self, role, value):
        self.role_models[role] = value
        self._sync_role_display(role)

    def _sync_role_display(self, role):
        """Show the effective model without saving it as an inherited override."""
        key = self.roles.get(role) or self.roles.get("translation")
        profile = next((p for p in self.profiles if p["id"] == key), None)
        model = self.role_models.get(role if self.roles.get(role) else "translation")
        inherited = self.inherited_models.get(role)
        if inherited is not None:
            inherited.setText(model or "")
            inherited.setVisible(bool(profile and model and not self.roles.get(role)))
        icon, alert = self.role_alerts[role]
        problem = False
        if profile:
            cfg = effective_config(self.dialog.config, [profile], {"translation": key})
            cfg.model = model or profile["model"]
            status = connection_status.status("translation", cfg)
            problem = status["state"] in ("missing", "failed")
            if problem:
                tone = "danger" if status["state"] == "failed" else "warning"
                alert.setIcon(icons.icon("alert-circle", 16, tone))
                text = " · ".join((i18n.tr(connection_status.ROLE_LABELS[role]),
                                   i18n.tr(self.STATE_TEXT[status["state"]]), i18n.tr("编辑连接")))
                alert.setAccessibleName(text)
                alert.setToolTip(text + "\n" + i18n.tr_dynamic(status["message"]))
        icon.setVisible(not problem)
        alert.setVisible(problem)
        self.update_level_selector(role)
        if role == "translation":
            for other in self.inherited_models:
                if not self.roles.get(other):
                    self._sync_role_display(other)

    def update_model_selector(self, role):
        box = self.model_selectors.get(role)
        if box is None:
            return
        profile = next((p for p in self.profiles if p["id"] == self.roles.get(role)), None)
        box.blockSignals(True)
        box.clear()
        if profile:
            models = list(dict.fromkeys([profile["model"], *profile.get("models", [])]))
            box.addItems(models)
            chosen = self.role_models.get(role, "")
            box.setCurrentText(chosen if chosen in models else profile["model"])
            self.role_models[role] = box.currentText()
            box.setEnabled(True)
        else:
            self.role_models[role] = ""
            box.setEnabled(False)
        box.setVisible(bool(profile))
        box.blockSignals(False)
        self._update_capability_warning(role)
        self._update_review_family_hint()
        self._sync_role_display(role)

    def _update_vision_hint(self):
        """「视觉」用途当前选中的模型：目录声明 / 实测结果 / 未知，三态如实显示。

        已知仅文本用警告色；未知保持中性——没有证据就不下结论（#48）。
        """
        hint = getattr(self, "vision_modality_hint", None)
        if hint is None:
            return
        profile = next((p for p in self.profiles if p["id"] == self.roles.get("vision")), None)
        model = str(self.role_models.get("vision") or "")
        if not profile or not model:
            hint.setVisible(False)
            return
        # #258：OCR 专用 / 翻译专用模型直接给出能力警告——它们能收图也可能「仅文本」未知，
        # 但都不会按结构化格式回答，比模态提示更该先说。
        from .model_capability import capability_warning
        capability = capability_warning("vision", model)
        if capability:
            hint.set_status(capability, "attention")
            hint.setToolTip("")
            hint.setVisible(True)
            return
        declared = (profile.get("model_modalities") or {}).get(model)
        if isinstance(declared, list) and declared:
            if "image" in declared:
                hint.set_status(i18n.tr('服务商目录标注该模型支持图像输入'), "done")
            else:
                hint.set_status(i18n.tr('服务商目录标注该模型仅接受文本输入'), "attention")
            hint.setToolTip("")
            hint.setVisible(True)
            return
        probe = connection_status.vision_probe_result(
            str(profile.get("provider") or ""), model, str(profile.get("base_url") or ""),
            str(profile.get("api_key") or ""))
        if probe:
            if probe["ok"]:
                hint.set_status(i18n.tr('「测试视觉」实测支持图像输入'), "done")
            else:
                hint.set_status(i18n.tr('「测试视觉」实测未通过图像输入'), "attention")
                hint.setToolTip(probe["message"])
            hint.setVisible(True)
            return
        hint.set_status(i18n.tr('输入类型未知；可在编辑连接里点「测试视觉」实测'), "idle")
        hint.setToolTip("")
        hint.setVisible(True)

    def _update_capability_warning(self, role):
        """翻译 / 审校：所选模型不匹配该角色时显示一行警告；视觉复用输入类型提示。"""
        if role == "vision":
            self._update_vision_hint()
            return
        warning = self.capability_warnings.get(role)
        if warning is None:
            return
        from .model_capability import capability_warning
        text = capability_warning(role, str(self.role_models.get(role) or ""))
        warning.set_status(text, "attention")
        warning.setVisible(bool(text))

    def _review_family_target(self, role):
        """Current connection/model for one role, or ``None`` when inherited."""
        profile = next((p for p in self.profiles
                        if p["id"] == self.roles.get(role)), None)
        if profile is None:
            return None
        return {
            "provider": str(profile.get("provider") or ""),
            "model": str(self.role_models.get(role) or profile.get("model") or ""),
            "base_url": str(profile.get("base_url") or ""),
        }

    def _review_family_candidates(self):
        candidates = []
        for profile in self.profiles:
            provider = str(profile.get("provider") or "")
            base_url = str(profile.get("base_url") or "")
            label = str(profile.get("name") or provider)
            models = [profile.get("model"), *(profile.get("models") or [])]
            for model in dict.fromkeys(str(item or "").strip() for item in models):
                if model:
                    candidates.append({"provider": provider, "model": model,
                                       "base_url": base_url, "label": label})
        return candidates

    def _update_review_family_hint(self):
        """#473: warn only when both families are known and identical."""
        hint = getattr(self, "review_family_hint", None)
        if hint is None:
            return
        translator = self._review_family_target("translation")
        reviewer = self._review_family_target("reviewer")
        if translator is None:
            hint.clear()
            return
        hint.set_hint(model_family.review_family_hint(
            translator, reviewer or translator, self._review_family_candidates(),
            reviewer_inherited=reviewer is None))

    def select(self, role):
        box = self.selectors.get(role) if role != "vision" else self.dialog.vision_connection_box
        self.roles[role] = str(box.currentData() or "")
        self.role_models.pop(role, None)
        self.update_model_selector(role)

    def add_model(self):
        """手动添加模型：加进目录并选中最后一个。"""
        box = self.dialog.model_box
        values = [m.strip() for m in self.models.text().split(",") if m.strip()]
        for value in values:
            if box.findText(value) < 0:
                box.addItem(value)
        if values:
            box.setCurrentText(values[-1])
        self.models.clear()

    def edit(self, key):
        p = next(p for p in self.profiles if p["id"] == key)
        self.editing = key
        self._thinking_mode = str(p.get("reasoning_mode") or "")
        self.editor_title.setText(i18n.tr('编辑连接'))
        self.save_button.setText(i18n.tr('测试并保存'))
        self.kind.set_value("custom" if p.get("custom") else "catalog")
        self.change_kind("custom" if p.get("custom") else "catalog")
        self.provider_id.setText(p.get("provider_id", ""))
        self.name.setText(p["name"])
        self.dialog.provider_box.setCurrentText(p["provider"])
        # 目录声明跟着这条连接的模型走：编辑已保存连接时先恢复它上次的目录信息
        # （provider 切换信号刚清空过，这里在模型填进去之后重新赋值）。
        self._catalog_modalities = {
            str(m): [str(x) for x in (v or [])]
            for m, v in (p.get("model_modalities") or {}).items()}
        # 密钥/地址要先落位再触发列表刷新：探测缓存按 连接+模型 指纹查，
        # 刷新发生在密钥还是空的时候会把「实测过」错画成「未知」。
        self.dialog.key_edit.setText(p.get("api_key", ""))
        self.dialog.base_edit.setText(p.get("base_url", ""))
        from folith.model_connections import connection_may_forward
        self.may_forward.setChecked(connection_may_forward(p))
        self.dialog.model_box.addItems([m for m in p.get("models", [])
                                       if self.dialog.model_box.findText(m) < 0])
        self.dialog.model_box.setCurrentText(p["model"])
        self.custom_settings.setChecked(bool(p.get("base_url")))
        self.dialog.reasoning_box.setCurrentIndex(max(0,
            self.dialog.reasoning_box.findData(p.get("reasoning_effort", ""))))
        self.dialog.thinking_box.setCurrentIndex(max(0,
            self.dialog.thinking_box.findData(p.get("reasoning_mode", ""))))

    def _report_error(self, error, message):
        if error is self.address_error and self.address_row.isHidden():
            self.custom_settings.setChecked(True)
        error.report(message)

        def reveal():
            if error.isVisible():
                self.editor_scroll.ensureWidgetVisible(error, 0, theme_module.SPACE["sm"])

        QTimer.singleShot(0, error, reveal)

    def _editor_profile(self, quiet=False):
        """把编辑区读成一条连接；填得不完整时返回 None（``quiet`` 时不写状态）。"""
        if not quiet:
            self._clear_errors()

        def fail(error, message):
            if not quiet:
                self._report_error(error, message)

        custom = self.kind.value() == "custom"
        provider_id = self.provider_id.text().strip()
        if custom and not provider_id:
            fail(self.id_error, i18n.tr("请填写提供商 ID。"))
            return None
        if custom and any(p.get("provider_id") == provider_id and p["id"] != self.editing
                          for p in self.profiles):
            fail(self.id_error, i18n.tr("这个提供商 ID 已被使用，请换一个。"))
            return None
        if not self.editing and not self._pending_id:
            self._pending_id = uuid.uuid4().hex
        p = {"id": self.editing or self._pending_id,
             "name": self.name.text().strip() or self.dialog.provider_box.currentText(),
             "provider_id": provider_id, "custom": custom,
             "reasoning_effort": (str(self.dialog.reasoning_box.currentData() or "")
                                  if self.dialog.reasoning_box.count() > 1
                                  else self.dialog.config.reasoning_effort),
             "reasoning_mode": (str(self.dialog.thinking_box.currentData() or "")
                                if self.dialog.thinking_box.count() > 1
                                else self._thinking_mode),
             "provider": self.dialog.provider_box.currentText(),
             "model": self.dialog.model_box.currentText().strip(),
             "api_key": self.dialog.key_edit.text().strip(),
             "base_url": self.dialog.base_edit.text().strip(),
             "may_forward": bool(self.may_forward.isChecked()),
             "protocol": "openai_compat" if custom else adapter.core.PROVIDERS[
                 self.dialog.provider_box.currentText()]["kind"]}
        box = self.dialog.model_box
        typed = [m.strip() for m in self.models.text().split(",") if m.strip()]
        p["models"] = list(dict.fromkeys(
            [box.itemText(i) for i in range(box.count())] + typed + [p["model"]]))
        # #48：目录声明过的输入模态随连接保存；「测试视觉」的实测结果不进配置——
        # 那是本机观测，在 connection_status 的缓存里按配置指纹失效。
        p["model_modalities"] = {m: [str(x) for x in (v or [])]
                                 for m, v in self._catalog_modalities.items()
                                 if m in p["models"]}
        if not p["reasoning_mode"]:
            # 这个模型没有经过验证的思考控件：不写档位，而不是写一个"服务默认"。
            # 否则任何一次保存都会替连接记下显式默认值，把 FOLITH_REASONING_MODE
            # 这个出口一起盖掉。
            del p["reasoning_mode"]
        if custom and not p["base_url"]:
            fail(self.address_error, i18n.tr("请填写 API 地址，例如 https://api.example.com/v1"))
            return None
        if not p["model"]:
            fail(self.model_error, i18n.tr('尚未填写模型名称'))
            return None
        try:
            if p["base_url"]:
                p["base_url"] = adapter.core.normalize_openai_base_url(p["base_url"])
            adapter.core.resolve_openai_base_url(p["provider"], p["base_url"])
        except ValueError as exc:
            fail(self.address_error, i18n.tr_dynamic(str(exc)))
            return None
        return p

    def pending_profile(self):
        """编辑区里看得见、但还没单独「保存」的那条连接；没有时返回 None。

        两种情况算数：正在编辑一条已保存的连接（改动以编辑区为准），或者还没有
        翻译连接、编辑区已经填好（它就是要用的那条）。页面上的保存 / 测试并保存
        都按用户眼前看到的内容来，不会悄悄丢掉编辑区里的改动。
        """
        if not self.editing and self.roles.get("translation"):
            return None
        return self._editor_profile(quiet=True)

    def adopt(self, config):
        """「测试并保存」落盘之后，列表跟上已保存的连接，编辑区清空。"""
        staged = any(p["id"] in (self._pending_id, self.editing) for p in config.connections
                     if p["id"])
        self.profiles = [dict(p) for p in config.connections]
        self.roles = dict(config.connection_roles)
        self.role_models = dict(config.connection_models)
        self.refresh()
        if staged:
            self.reset()

    def save(self):
        p = self._editor_profile()
        if p is None:
            return False
        old = self.profiles
        old_roles = dict(self.roles)
        old_models = dict(self.role_models)
        self.profiles = [p if c["id"] == p["id"] else c for c in old]
        if not self.editing:
            self.profiles.append(p)
        if not self.roles.get("translation"):
            self.roles["translation"] = p["id"]
        for role in self.roles:
            self.update_model_selector(role)
        if self.persist():
            self.search.clear()
            self.refresh()
            index = next(i for i, profile in enumerate(self.profiles) if profile["id"] == p["id"])
            target = self._entries[index][0]
            QTimer.singleShot(0, target, lambda: self.list_scroll.ensureWidgetVisible(target))
            self.reset()
            return True
        self.profiles = old
        self.roles = old_roles
        self.role_models = old_models
        return False

    def persist(self):
        from .dialogs import _set_status
        import dataclasses
        base = dataclasses.replace(self.dialog.config, connection_models=dict(self.role_models))
        cfg = effective_config(base, self.profiles, self.roles)
        try:
            # Keep environment-derived credentials out of the saved profile.
            self.dialog._apply_vision()
            cfg.save()
        except Exception as exc:
            _set_status(self.dialog._status, str(exc), "danger")
            return False
        self.dialog.config = cfg
        self.dialog.connectionApplied.emit()
        _set_status(self.dialog._status, i18n.tr('已保存'), "ok")
        return True

    def confirm_delete(self, key, name):
        from . import bootstrap, prompts

        if not bootstrap.automation() and not prompts.ConfirmDialog.ask(
                self.dialog, i18n.tr('删除连接'),
                i18n.tr('删除「{v0}」？用到它的用途会改为未选择，密钥一并删除。', v0=name),
                yes=i18n.tr('删除'), no=i18n.tr('取消'), tone="danger"):
            return
        self.delete(key)

    def delete(self, key):
        old = self.profiles
        old_roles = dict(self.roles)
        self.roles = {role: "" if selected == key else selected
                      for role, selected in self.roles.items()}
        self.profiles = [p for p in old if p["id"] != key]
        if self.persist():
            self.refresh()
            if self.editing == key:
                self.reset()
        else:
            self.profiles = old
            self.roles = old_roles
