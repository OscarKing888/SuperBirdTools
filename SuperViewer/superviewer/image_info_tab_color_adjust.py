"""Flat adjustment groups backed by the existing ordered, repeatable recipe."""
from copy import deepcopy
import html
from pathlib import Path

try:
    from PyQt6.QtCore import QSignalBlocker, QTimer
    from PyQt6.QtWidgets import QCheckBox, QLabel, QPushButton, QToolButton, QMenu, QHBoxLayout, QVBoxLayout, QWidget, QFileDialog, QScrollArea
except ImportError:
    from PyQt5.QtCore import QSignalBlocker, QTimer
    from PyQt5.QtWidgets import QCheckBox, QLabel, QPushButton, QToolButton, QMenu, QHBoxLayout, QVBoxLayout, QWidget, QFileDialog, QScrollArea

from app_common.collapsible_section import CollapsibleSection
from app_common.file_browser._browser_core import _get_cached_actual_path
from app_common.photo_edit.catalog import ADJUSTMENT_TITLES, adjustment_defaults
from app_common.photo_edit.auto_adjust import auto_step_mode, can_auto_adjust
from app_common.photo_edit.model import AdjustmentStep
from .image_info_tab_photo_edit import ImageInfoTabPanel_PhotoEdit
from .photo_edit_forms import AdjustmentForm
from .photo_edit_controller import source_key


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

    def __init__(self, controller, parent=None, *, files=None):
        self._files = files
        self._batch_dialog = None
        super().__init__(controller, parent)
        controller.batch.progress.connect(self._batch_progress)
        controller.batch.item_finished.connect(self._batch_item_finished)
        controller.batch.finished.connect(self._batch_finished)

    def create_ui(self):
        super().create_ui()
        self.apply_all_button = QPushButton("应用到全部图片", self)
        self.apply_all_button.setToolTip(
            "用当前照片的调色步骤替换当前列表（筛选后）全部图片的调色步骤，包括顺序和启用状态；"
            "各图片的 Camera RAW 参数和编辑底图保持不变。仅写 XMP，不修改原图。")
        self.apply_all_button.clicked.connect(self._apply_all)
        self.layout().insertWidget(self.layout().count() - 1, self.apply_all_button)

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
        note = QLabel("已启用的调整按下方顺序处理；收起分组不关闭效果。", self)
        note.setWordWrap(True)
        body.addWidget(note)
        row = QHBoxLayout()
        self.expand_all = QPushButton("全部展开", self)
        self.collapse_all = QPushButton("全部收起", self)
        self.locate_curve = QPushButton("定位曲线", self)
        self.locate_curve.setToolTip("展开并定位第一个曲线组，不改变已有效果。")
        self.expand_all.clicked.connect(lambda: self.set_groups_expanded(True))
        self.collapse_all.clicked.connect(lambda: self.set_groups_expanded(False))
        self.locate_curve.clicked.connect(
            lambda: self._reveal_group(next(group for group in self.groups if group.kind == "curves")))
        row.addWidget(self.expand_all)
        row.addWidget(self.collapse_all)
        row.addWidget(self.locate_curve)
        body.addLayout(row)
        host = QWidget(self)
        self.groups_layout = QVBoxLayout(host)
        self.groups_layout.setContentsMargins(0, 0, 0, 0)
        self.groups = [AdjustmentGroup(kind, self) for kind in ADJUSTMENT_TITLES]
        for group in self.groups:
            self.groups_layout.addWidget(group)
        body.addWidget(host)
        body.addStretch(1)

    def set_groups_expanded(self, expanded):
        for group in self.groups:
            group.set_expanded(expanded)

    def _update_state(self):
        super()._update_state()
        session = self._session()
        busy = bool(self.controller._operations.get(source_key(self.current_photo_path())))
        available = bool(session and not busy and not self.controller._file_busy
                         and not self.controller._suspended and not self.controller._closing
                         and not self.controller.batch.locks(self.current_photo_path())
                         and can_auto_adjust(session.state.current.recipe))
        self.auto_button.setEnabled(available)
        self.auto_button.setText("自动调节中…" if busy else "一键自动调节")
        batch = self.controller.batch
        self.apply_all_button.setText("查看全部应用进度…" if batch.busy else "应用到全部图片")
        self.apply_all_button.setEnabled(batch.busy or
            self._files is not None and batch.can_start(self.current_photo_path()))
        if session and not can_auto_adjust(session.state.current.recipe):
            self.auto_button.setToolTip("最多支持 64 个步骤，请为缺少的基础调节组腾出位置后重试。")
        else:
            self.auto_button.setToolTip("分析暗部、中灰和高光，调整反差和颜色。可在曲线组继续微调。重复点击重新计算，支持一次撤销。")

    def hideEvent(self, event):
        # 切换页签可能使控件收不到松开事件。完成最后一次编辑后让两页重新同步。
        live = self.controller.curve_preview
        if live and live.dragging and not self.controller._closing:
            self.controller.finish_gesture()
        super().hideEvent(event)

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
            scroll.verticalScrollBar().setValue(group.mapTo(self.content, group.rect().topLeft()).y())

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
