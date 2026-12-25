"""调色页按显影、外观和有序调色步骤排列，共用一个滚动区。"""
from copy import deepcopy
from dataclasses import replace
import html
from pathlib import Path

try:
    from PyQt6.QtCore import QSignalBlocker, QTimer, Qt, pyqtSignal
    from PyQt6.QtWidgets import QCheckBox, QComboBox, QLabel, QPushButton, QToolButton, QMenu, QHBoxLayout, QVBoxLayout, QWidget, QFileDialog, QScrollArea, QSizePolicy
except ImportError:
    from PyQt5.QtCore import QSignalBlocker, QTimer, Qt, pyqtSignal
    from PyQt5.QtWidgets import QCheckBox, QComboBox, QLabel, QPushButton, QToolButton, QMenu, QHBoxLayout, QVBoxLayout, QWidget, QFileDialog, QScrollArea, QSizePolicy

from app_common.collapsible_section import CollapsibleSection
from app_common.file_browser._browser_core import _get_cached_actual_path
from app_common.image_output_paths import validate_output_options
from app_common.photo_edit.catalog import ADJUSTMENT_TITLES, adjustment_defaults
from app_common.photo_edit.auto_adjust import auto_step_mode, can_auto_adjust
from app_common.photo_edit.model import AdjustmentStep
from .image_info_tab_photo_edit import ImageInfoTabPanel_PhotoEdit, add_action_row
from .photo_edit_forms import AdjustmentForm
from .photo_edit_controller import current_output_options, source_key
from .photo_edit_export import PhotoExport
from .sony_look_section import LocalPathEdit, SonyLookSection
from .sony_look_task import input_path


def adjustment_sections(steps):
    """Include unused types without changing the relative order of saved steps."""
    sections = [(step.kind, step) for step in steps]
    present = {step.kind for step in steps}
    ranks = {kind: index for index, kind in enumerate(ADJUSTMENT_TITLES)}
    for kind in ADJUSTMENT_TITLES:
        if kind not in present:
            index = next((i for i, (other, _) in enumerate(sections)
                          if ranks[other] > ranks[kind]), len(sections))
            sections.insert(index, (kind, None))
    return sections


class AdjustmentGroup(CollapsibleSection):
    """Visibility belongs to the section; enabled/parameters belong to the recipe."""

    def __init__(self, kind, panel):
        super().__init__(ADJUSTMENT_TITLES[kind], panel)
        self.kind = kind
        self.step_id = None
        self.add_button = QToolButton(self)
        self.add_button.setText("＋")
        self.add_button.setAccessibleName("在" + ADJUSTMENT_TITLES[kind] + "之后添加处理")
        self.add_button.setPopupMode(getattr(QToolButton, "ToolButtonPopupMode", QToolButton).InstantPopup)
        self.add_menu = QMenu(self.add_button)
        for new_kind, title in ADJUSTMENT_TITLES.items():
            action = self.add_menu.addAction(title)
            action.setData(new_kind)
            action.triggered.connect(lambda _checked=False, kind=new_kind: panel.add_step_after(self, kind))
        self.add_button.setMenu(self.add_menu)
        # Keep the shared disclosure button and body; only extend the header row.
        self.layout().removeWidget(self.header_button)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(0)
        header.addWidget(self.header_button, 1)
        header.addWidget(self.add_button)
        self.layout().insertLayout(0, header)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.enabled = QCheckBox("启用", self.body)
        self.enabled.setAccessibleName("启用" + ADJUSTMENT_TITLES[kind])
        self.position = QLabel(self.body)
        self.actions = QToolButton(self.body)
        self.actions.setText("操作")
        self.actions.setAccessibleName(ADJUSTMENT_TITLES[kind] + "操作")
        self.actions.setPopupMode(getattr(QToolButton, "ToolButtonPopupMode", QToolButton).InstantPopup)
        menu = QMenu(self.actions)
        self.move_up = menu.addAction("上移", lambda: panel.move_step(self, -1))
        self.move_down = menu.addAction("下移", lambda: panel.move_step(self, 1))
        menu.addSeparator()
        self.duplicate = menu.addAction("复制此调整", lambda: panel.duplicate_step(self))
        self.remove = menu.addAction("移除此调整", lambda: panel.remove_step(self))
        self.actions.setMenu(menu)
        row.addWidget(self.enabled)
        row.addStretch(1)
        row.addWidget(self.position)
        row.addWidget(self.actions)
        body.addLayout(row)
        self.form = AdjustmentForm(kind, self.body)
        if kind == "curves":
            panel.bind_curve_histogram(self.form.curve_editor)
        body.addWidget(self.form)
        self.enabled.toggled.connect(lambda value: panel.set_step_enabled(self, value))
        self.form.changed.connect(lambda value, commit: panel.set_step_params(self, value, commit))
        self.form.invalid.connect(lambda error: panel._error_changed(panel.current_photo_path(), error))
        self.form.lut_requested.connect(lambda: panel.import_lut(self))
        self.sync(None, None, 0)

    def sync(self, step, index, count):
        self.step_id = step.id if step else None
        enabled = bool(step and step.enabled)
        with QSignalBlocker(self.enabled):
            self.enabled.setChecked(enabled)
        self.form.setEnabled(enabled)
        values = step.params if step else adjustment_defaults(self.kind)
        # Save notifications and edits in other groups must not reset a focused field.
        if self.form.values != values:
            self.form.set_values(values)
        self.position.setText(f"第 {index + 1} 步" if index is not None else "")
        self.actions.setEnabled(step is not None)
        self.move_up.setEnabled(index is not None and index > 0)
        self.move_down.setEnabled(index is not None and index < count - 1)
        self.duplicate.setEnabled(step is not None and count < 64)
        self.enabled.setEnabled(step is not None or count < 64)
        can_add = count + (1 if step else 2) <= 64
        self.add_button.setEnabled(can_add)
        self.add_button.setToolTip("在此组之后添加处理" if can_add else "最多支持 64 个步骤，已无足够位置添加处理。")
        suffix = "" if enabled else "（未启用）"
        mode = auto_step_mode(step) if step else None
        self.setTitle(ADJUSTMENT_TITLES[self.kind] + (" · 自动" if mode else "") + suffix)


class ImageInfoTabPanel_ColorAdjust(ImageInfoTabPanel_PhotoEdit):
    tab_title = "调色"
    batch_export_requested = pyqtSignal(object, object, int)

    def __init__(self, controller, parent=None, *, files=None):
        self._files = files
        self._batch_dialog = None
        self._output_defaults = None
        super().__init__(controller, parent)
        controller.batch.progress.connect(self._batch_progress)
        controller.batch.item_finished.connect(self._batch_item_finished)
        controller.batch.finished.connect(self._batch_finished)

    def create_footer(self, layout):
        self.reset_button.setToolTip("重置调色步骤，保留当前底图、降噪和外观。")
        add_action_row(layout, self.undo_button, self.redo_button, self.reset_button)
        self.apply_all_button = QPushButton("应用调色到全部图片", self)
        self.apply_all_button.setToolTip(
            "将当前调色步骤、顺序和启用状态应用到筛选后的全部图片。"
            "保留每张照片的底图、降噪、外观及 Camera RAW 参数。仅写 XMP，不修改原图。")
        self.apply_all_button.clicked.connect(self._apply_all)
        add_action_row(layout, self.apply_all_button, self.more)
        row = QHBoxLayout()
        self.directory = LocalPathEdit(self)
        self.directory.setAccessibleName("成片输出目录")
        self.directory.setClearButtonEnabled(True)
        self.choose_directory = QToolButton(self)
        self.choose_directory.setText("…")
        self.choose_directory.setAccessibleName("选择成片输出目录")
        self.choose_directory.setToolTip("选择成片输出目录")
        self.choose_directory.clicked.connect(self._choose_directory)
        row.addWidget(self.export_format)
        row.addWidget(self.directory, 1)
        row.addWidget(self.choose_directory)
        layout.addLayout(row)
        self.export_button.setText("单张导出")
        self.batch_export_button = QPushButton("批量导出", self)
        self.batch_export_button.setToolTip("将当前降噪、PP/LUT 和调色参数应用到选中照片并逐张导出，保留各自的编辑记录。")
        self.batch_export_button.clicked.connect(lambda: self._export(batch=True))
        add_action_row(layout, self.export_button, self.batch_export_button)
        order = (self.reset_button, self.apply_all_button, self.more, self.export_format, self.directory,
                 self.choose_directory, self.export_button, self.batch_export_button)
        for first, following in zip(order, order[1:]):
            QWidget.setTabOrder(first, following)
        self.refresh_output_options()

    def refresh_output_options(self):
        options = current_output_options()
        if self._output_defaults == options:
            return
        if not self._output_defaults or options.format != self._output_defaults.format:
            self.export_format.setCurrentIndex(self.export_format.findData(options.format))
        self._output_defaults = options
        hint = {"source_subdir": "子目录 " + options.subdir, "source_dir": "与原图同目录",
                "sibling_dir": "平级目录 · " + options.subdir, "fixed": options.output_directory,
                "ask": "导出时选择目录"}[options.output_mode]
        self.directory.setPlaceholderText(hint)
        self.directory.setToolTip(f"可拖入或粘贴输出目录，重名自动编号。留空使用照片编辑设置（{hint}）。")

    def _choose_directory(self):
        initial = (self.directory.text().strip() or self._output_defaults.output_directory
                   or str(Path(self.current_photo_path()).parent))
        path = QFileDialog.getExistingDirectory(self, "选择成片输出目录", initial)
        if path:
            self.directory.setText(path)

    def _export_plan(self, session):
        # 在打开目录选择框之前固定当前视口、显影选择和未自动保存的调色步骤。
        self.refresh_output_options()
        state = session.snapshot()
        section = self.sony_looks
        active = section.use_development or self.controller.developed_input(state.source) is not None
        look = section.extra.value() if active else None
        key = section._selection() if look else None
        fmt = self.export_format.currentData()
        options = replace(self._output_defaults, format="png" if fmt == "png8" else fmt)
        directory = self.directory.text().strip()
        if directory:
            options = replace(options, output_mode="fixed", output_directory=str(input_path(directory, Path(state.source))))
        elif options.output_mode == "ask":
            directory = QFileDialog.getExistingDirectory(self, "选择成片输出目录",
                                                          options.output_directory or str(Path(state.source).parent))
            if not directory or session is not self._session() or (key and key != section._selection()):
                return None
            options = replace(options, output_directory=directory)
        validate_output_options(options)
        return PhotoExport(state, options, fmt == "png8", look, key.raw if key else None, key.external if key else None)

    def _export(self, *, batch=False):
        section = self.sony_looks
        if section.exporting:
            section._cancel()
            return
        session = self._session()
        if not session or not self.export_button.isEnabled() or (batch and self._files is None):
            return
        paths = tuple(self._files.selected_photo_paths()) if batch else ()
        if batch and not paths:
            self._operation_message = "请在照片列表中选择要导出的照片。"
            self._update_state()
            return
        try:
            plan = self._export_plan(session)
        except (OSError, RuntimeError, ValueError) as exc:
            self._operation_message = str(exc)
            self._update_state()
            return
        if plan is None:
            return
        if batch:
            self.batch_export_requested.emit(paths, plan, section.extra.capacity.currentData())
            return
        if plan.look:
            section.export_final(plan)
        else:
            cache = self.controller.cache
            if not self.controller.run_operation("export", lambda snapshot, stop:
                                                 plan.publish(snapshot.source, stop, cache=cache), source=plan.state.source):
                return
        self._operation_message = "正在生成完整分辨率成片…"
        self._update_state()

    def _export_message(self, source, message):
        if self._matches(source):
            self._operation_message = message
            self._update_state()

    def scroll_page(self):
        # 文件和底图来源共用一行。等待新底图时保留源选择，避免把旧来源误认为这次显影。
        heading = QHBoxLayout()
        self.target.setWordWrap(False)
        self.target.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Ignored,
                                  self.target.sizePolicy().verticalPolicy())
        self.input.setSizeAdjustPolicy(getattr(QComboBox, "SizeAdjustPolicy", QComboBox).AdjustToMinimumContentsLengthWithIcon)
        self.input.setMinimumContentsLength(9)
        self.pending_source = QLabel(self)
        self.pending_source.hide()
        heading.addWidget(self.target, 4)
        heading.addWidget(self.input, 5)
        heading.addWidget(self.pending_source, 5)
        self.layout().insertLayout(0, heading)
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.expand_all = QPushButton("全部展开", page)
        self.collapse_all = QPushButton("全部收起", page)
        self.locate_curve = QPushButton("定位曲线", page)
        self.locate_curve.setToolTip("展开并定位第一个曲线组，不改变已有效果。")
        self.expand_all.clicked.connect(lambda: self.set_groups_expanded(True))
        self.collapse_all.clicked.connect(lambda: self.set_groups_expanded(False))
        self.locate_curve.clicked.connect(
            lambda: self._reveal_group(next(group for group in self.groups if group.kind == "curves")))
        add_action_row(layout, self.expand_all, self.collapse_all, self.locate_curve)
        # 显影可以独立读取原片，在编辑会话载入前也可使用。
        self.export_format = QComboBox(self)
        self.export_format.setAccessibleName("成片导出格式")
        for fmt, label in (("png", "PNG · 16 位"), ("png8", "PNG · 8 位"),
                           ("tiff", "TIFF · 16 位"), ("jpeg", "JPEG · 8 位")):
            self.export_format.addItem(label, fmt)
        self.sony_looks = SonyLookSection(page, export_format=self.export_format)
        # 反馈区位于外层布局。滚动到曲线、折叠分组时，进度与取消仍在原位。
        self.layout().addWidget(self.sony_looks.feedback)
        self.sony_looks.extra.layer_button.clicked.connect(self._add_lookup)
        self.sony_looks.preview_pending_changed.connect(self._update_actions)
        self.sony_looks.export_state_changed.connect(self._update_actions)
        self.sony_looks.export_message.connect(self._export_message)
        layout.addWidget(self.sony_looks)
        layout.addWidget(self.content)
        QWidget.setTabOrder(self.locate_curve, self.sony_looks.extra.recipe)
        return page

    def refresh_ui(self):
        self.sony_looks.set_target(self.current_photo_path(), self._target_name)
        super().refresh_ui()

    def request_shutdown(self):
        self.sony_looks.request_shutdown()
        super().request_shutdown()

    def shutdown(self, *, wait_timeout_ms=0):
        looks_done = self.sony_looks.shutdown(wait_timeout_ms)
        return super().shutdown(wait_timeout_ms=wait_timeout_ms) and looks_done

    def _apply_all(self):
        batch = self.controller.batch
        if batch.busy:
            if self._batch_dialog is not None:
                self._batch_dialog.show()
                self._batch_dialog.raise_()
            return
        if self._files is None or not batch.can_start(self.current_photo_path()):
            return
        # The filtered dataset includes rows not yet materialized in the view.
        # An empty filtered list must never fall back to all unfiltered files.
        paths = [_get_cached_actual_path(path) or path
                 for path in tuple(self._files._filtered_files)]
        if not batch.start(self.current_photo_path(), paths):
            self._operation_message = "当前列表中没有可应用的图片。"
            self._update_state()
            return
        from .bird_identification_controller import BirdIDProgressDialog
        if self._batch_dialog is not None:
            self._batch_dialog.close()
            self._batch_dialog.deleteLater()
        dialog = self._batch_dialog = BirdIDProgressDialog(self)
        dialog.setWindowTitle("调色 · 应用到全部图片")
        dialog.label.setText("准备应用调色参数…")
        dialog.bar.setRange(0, len(batch.paths))
        dialog.summary.setWordWrap(True)
        dialog.summary.setText(
            "已固定当前列表与调色参数；保留每张照片的 Camera RAW 和编辑底图。"
            "停止后保留已完成的结果。")
        dialog.cancel_requested.connect(batch.stop)
        dialog.rejected.connect(batch.stop)
        dialog.show()
        self.editing_started.emit(self.current_photo_path())

    def _batch_progress(self, done, total, source):
        if self._batch_dialog is not None:
            self._batch_dialog.bar.setValue(done)
            self._batch_dialog.label.setText(f"已处理 {done}/{total} 张：{Path(source).name}")

    def _batch_item_finished(self, source, outcome):
        if self._batch_dialog is not None:
            self._batch_dialog.details.append(html.escape(f"{source}\n{outcome}").replace("\n", "<br>"))

    def _batch_finished(self, message):
        if self._batch_dialog is not None:
            self._batch_dialog.finish(message)
            if self.controller._closing:
                self._batch_dialog.close()
        self._operation_message = message
        self._update_state()

    def create_editor(self, body):
        self._reveal_request = None
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.timeout.connect(self._finish_reveal)
        self.auto_button = QPushButton("一键自动调节", self)
        self.auto_button.clicked.connect(self._auto_adjust)
        body.addWidget(self.auto_button)
        note = QLabel("调色按下方顺序生效，收起分组保留效果。", self)
        note.setWordWrap(True)
        body.addWidget(note)
        host = QWidget(self)
        self.groups_layout = QVBoxLayout(host)
        self.groups_layout.setContentsMargins(0, 0, 0, 0)
        self.groups = [AdjustmentGroup(kind, self) for kind in ADJUSTMENT_TITLES]
        for group in self.groups:
            self.groups_layout.addWidget(group)
        body.addWidget(host)
        body.addStretch(1)

    def set_groups_expanded(self, expanded):
        for group in (*self.sony_looks.groups, *self.groups):
            group.set_expanded(expanded)

    def _fit_header(self):
        name = Path(self.current_photo_path()).name if self.current_photo_path() else "选择照片"
        title = (self._target_name + " · " if self._target_name else "") + name
        self.target.setText(self.target.fontMetrics().elidedText(
            title, getattr(Qt, "TextElideMode", Qt).ElideMiddle, max(1, self.target.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "target"):
            self._fit_header()

    def _update_state(self):
        super()._update_state()
        self._fit_header()
        # 完整处理信息在下方状态和工具提示中保留，底图下拉只显示来源。
        with QSignalBlocker(self.input):
            index = self.input.findData("__developed__")
            if index >= 0:
                full = self.input.itemText(index)
                self.input.setItemData(index, full, getattr(Qt, "ItemDataRole", Qt).ToolTipRole)
                self.input.setItemText(index, " · ".join(full.split(" · ")[:2]))
        available = not self.controller._file_busy and not self.controller.batch.locks(self.current_photo_path())
        self.sony_looks.setEnabled(available)
        self.sony_looks.feedback.setEnabled(available)
        self.locate_curve.setEnabled(self.content.isEnabled())
        self._update_actions()

    def _update_actions(self):
        session = self._session()
        busy = bool(self.controller._operations.get(source_key(self.current_photo_path())))
        # 自动分析需要现成的底图。单张导出可等待已在处理的显影任务。
        section = self.sony_looks
        pending = section.preview_pending()
        # 有显影入口的照片只保留一个主风格选择器。旧配方与新增的有序 LUT 层仍在原位置。
        integrated = bool(section.raw and section.photo)
        self.input.setVisible(not pending)
        self.pending_source.setVisible(pending)
        if pending:
            self.pending_source.setText("正在更新 · " + section.source_label())
        self.status.setVisible(bool(self.status.text()) and not (
            integrated and (self.status.text() == "调色参数修改后自动保存"
                            or self.status.text() == section.status.text())))

        extra = [group for group in self.groups if group.kind == "colorLookup"]
        for group in extra:
            group.setVisible(not integrated or bool(group.step_id))
        section.extra.layer_button.setText("管理附加 LUT…" if any(g.step_id for g in extra) else "添加 LUT 调色步骤…")
        section.extra.layer_button.setEnabled(bool(session and self.content.isEnabled() and not section.exporting))
        live = self.controller.curve_preview
        editable = bool(session and self.content.isEnabled() and not (live and live.dragging)
                        and not self.controller._closing and not self.controller._suspended)
        ready = editable and not pending and not section.exporting
        self.input.setEnabled(ready)
        available = editable and not busy and section.can_export()
        self.export_button.setText("取消导出" if section.exporting else "单张导出")
        self.export_button.setToolTip("取消本次成片导出" if section.exporting else
                                      "按降噪、PP/LUT、调色顺序导出当前照片。原片对照不影响成片。")
        self.export_button.setEnabled(available or (section.exporting and section.cancel_button.isEnabled()))
        self.batch_export_button.setEnabled(available and self._files is not None)
        for widget in (self.export_format, self.directory, self.choose_directory):
            widget.setEnabled(not section.exporting)
        self.auto_button.setEnabled(ready and not busy and can_auto_adjust(session.state.current.recipe))
        self.auto_button.setText("自动调节中…" if busy else "一键自动调节")
        batch = self.controller.batch
        self.apply_all_button.setText("查看全部应用进度…" if batch.busy else "应用调色到全部图片")
        self.apply_all_button.setEnabled(batch.busy or
            self._files is not None and batch.can_start(self.current_photo_path()))
        if pending:
            self.auto_button.setToolTip("正在更新降噪和外观，完成后可自动调节。")
        elif session and not can_auto_adjust(session.state.current.recipe):
            self.auto_button.setToolTip("最多支持 64 个步骤，请为缺少的基础调节组腾出位置后重试。")
        else:
            self.auto_button.setToolTip("分析暗部、中灰和高光，调整反差和颜色。可在曲线组继续微调。重复点击重新计算，支持一次撤销。")

    def _auto_adjust(self):
        self._operation_message = ""
        if self.controller.auto_adjust(source=self.current_photo_path()):
            self._operation_message = "正在分析照片并计算自动调节…"
            self._update_state()

    def _operation_finished(self, source, operation, value):
        if operation != "auto-adjust":
            return super()._operation_finished(source, operation, value)
        if self._matches(source):
            self._operation_message = ("自动调节已完成，下方各组已显示参数，可继续微调。"
                                       if value.changed else "自动参数未改变，已切换到编辑效果。")
            self._update_state()
            for group in self.groups:
                if group.step_id in value.step_ids:
                    group.set_expanded(True)
                    group.form.show_auto_values()
            # 重复自动计算也要退出原图比较，否则参数未变时会一直显示“调整前”。
            self.editing_started.emit(source)

    def apply_theme(self, colors=None):
        super().apply_theme(colors)
        # Qt stylesheet widgets can retain their creation palette across an app
        # palette change. Propagate the host palette without recreating editors.
        for group in self.groups:
            for widget in (group, *group.findChildren(QWidget)):
                widget.setPalette(self.palette())

    def update_editor(self, recipe):
        remaining = list(self.groups)
        by_id = {group.step_id: group for group in remaining if group.step_id}
        indices = {step.id: i for i, step in enumerate(recipe.steps)}
        groups = []
        for kind, step in adjustment_sections(recipe.steps):
            group = by_id.get(step.id) if step else None
            if group is None or group.kind != kind:
                group = next((candidate for candidate in remaining
                              if candidate.kind == kind and candidate.step_id not in indices), None)
            if group is None:
                group = AdjustmentGroup(kind, self)
            else:
                remaining.remove(group)
            group.sync(step, indices.get(step.id) if step else None, len(recipe.steps))
            groups.append(group)
        for group in remaining:
            self.groups_layout.removeWidget(group)
            group.hide()
            group.deleteLater()
        for index, group in enumerate(groups):
            item = self.groups_layout.itemAt(index)
            if item is None or item.widget() is not group:
                self.groups_layout.insertWidget(index, group)
                group.show()
        self.groups = groups

    def _add_lookup(self):
        group = next(item for item in self.groups if item.kind == "colorLookup")
        if group.step_id is None:
            self.set_step_enabled(group, True)
            if group.step_id is None:
                self._operation_message = "无法添加 LUT，请检查调色步骤数量或等待编辑操作完成。"
                self._update_state()
                return
        self._reveal_group(group)

    def _recipe_step(self, group):
        session = self._session()
        if session and not self._refreshing and group in self.groups:
            recipe = session.state.current.recipe.validated()
            index = next((i for i, step in enumerate(recipe.steps) if step.id == group.step_id), None)
            return recipe, index
        return None, None

    def set_step_enabled(self, group, enabled):
        recipe, index = self._recipe_step(group)
        if recipe is None:
            return
        if index is None:
            if not enabled or len(recipe.steps) >= 64:
                return
            # Empty groups occupy visible insertion slots, not recipe/history entries.
            index = sum(other.step_id is not None for other in self.groups[:self.groups.index(group)])
            recipe.steps.insert(index, AdjustmentStep(group.kind, adjustment_defaults(group.kind)))
        else:
            recipe.steps[index].enabled = enabled
        self.apply_recipe(recipe)

    def set_step_params(self, group, value, commit):
        recipe, index = self._recipe_step(group)
        if index is not None and recipe.steps[index].enabled:
            recipe.steps[index].params = value
            self.apply_recipe(recipe, commit, curve_id=group.step_id if group.kind == "curves" else None)

    def add_step_after(self, group, kind):
        recipe, index = self._recipe_step(group)
        if recipe is None or kind not in ADJUSTMENT_TITLES:
            return
        if len(recipe.steps) + (1 if index is not None else 2) > 64:
            return
        if index is None:
            # An unused group has no stored position yet. Retain it as disabled
            # so the new step stays after this anchor when the recipe is reloaded.
            index = sum(other.step_id is not None for other in self.groups[:self.groups.index(group)])
            recipe.steps.insert(index, AdjustmentStep(group.kind, adjustment_defaults(group.kind), enabled=False))
        step = AdjustmentStep(kind, adjustment_defaults(kind))
        recipe.steps.insert(index + 1, step)
        self.apply_recipe(recipe)
        added = next((item for item in self.groups if item.step_id == step.id), None)
        if added is not None:
            self._reveal_group(added)

    def _reveal_group(self, group):
        session = self._session()
        if session:
            group.set_expanded(True)
            # 未启用的曲线可能没有步骤 ID，还需保留分组身份。
            self._reveal_request = (self.current_photo_path(), session.state.active, group, group.step_id)
            self._reveal_timer.start(0)

    def _finish_reveal(self):
        request, self._reveal_request = self._reveal_request, None
        session = self._session()
        if not request or not session or not self.isVisible():
            return
        source, active, group, step_id = request
        if source != self.current_photo_path() or active != session.state.active:
            return
        if group not in self.groups or group.step_id != step_id or not group.is_expanded():
            return
        group.header_button.setFocus()
        scroll = self.findChild(QScrollArea)
        if scroll is not None:
            # 显影组的高度随格式和折叠状态变化，按整个滚动页定位。
            scroll.verticalScrollBar().setValue(group.mapTo(scroll.widget(), group.rect().topLeft()).y())

    def move_step(self, group, delta):
        recipe, index = self._recipe_step(group)
        if index is not None and 0 <= index + delta < len(recipe.steps):
            recipe.steps[index], recipe.steps[index + delta] = recipe.steps[index + delta], recipe.steps[index]
            self.apply_recipe(recipe)

    def duplicate_step(self, group):
        recipe, index = self._recipe_step(group)
        if index is not None and len(recipe.steps) < 64:
            step = recipe.steps[index]
            recipe.steps.insert(index + 1, AdjustmentStep(step.kind, deepcopy(step.params), step.enabled))
            self.apply_recipe(recipe)

    def remove_step(self, group):
        recipe, index = self._recipe_step(group)
        if index is not None:
            recipe.steps.pop(index)
            self.apply_recipe(recipe)

    def reset_editor(self):
        session = self._session()
        if session:
            recipe = session.state.current.recipe.validated()
            recipe.steps = []
            self.apply_recipe(recipe)

    def import_lut(self, group):
        recipe, index = self._recipe_step(group)
        if index is None:
            return
        step_id = recipe.steps[index].id
        path, _ = QFileDialog.getOpenFileName(self, "导入颜色查找表", "", "LUT (*.cube *.3dl *.look)")
        if not path:
            return

        def prepare(snapshot, cancelled):
            from app_common.photo_edit.assets import import_lut
            from app_common.image_processing_types import check_cancelled
            check_cancelled(cancelled)
            return import_lut(snapshot.source, path)

        def apply(session, reference):
            recipe = session.state.current.recipe.validated()
            for item in recipe.steps:
                if item.id == step_id:
                    item.params.update(asset=reference, builtin="")
                    session.edit(recipe)
                    break

        self.controller.run_operation("import-lut", prepare, apply=apply)
