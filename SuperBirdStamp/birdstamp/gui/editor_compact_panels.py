"""三栏工作区的模板操作、导出设置与常驻操作。"""
from pathlib import Path

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSizePolicy, QWidget,
)

from app_common.toggle_button import ToggleToolButton
from .editor_export_settings_popup import ExportSettingsPopup
from .editor_utils import configure_form_layout


class TemplateCropHeader(QWidget):
    """选择器独占首行，四个等宽操作按可见宽度分成一、二或四列。"""

    def __init__(self, selector, manage, save_as, reset, apply_all, hint):
        super().__init__()
        self.selector = selector
        self.buttons = (manage, save_as, reset, apply_all)
        self.hint = hint
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        selector.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for button in self.buttons:
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._columns = 0
        self._arrange()

    def _arrange(self):
        gap = self.grid.horizontalSpacing()
        sizes = [button.sizeHint() for button in self.buttons]
        button_width = max(size.width() for size in sizes)
        control_height = max(size.height() for size in sizes)
        if self.grid.rowMinimumHeight(0) != control_height:
            self.grid.setRowMinimumHeight(0, control_height)
        width = max(1, self.contentsRect().width())
        columns = max(1, min(len(self.buttons), (width + gap) // (button_width + gap)))
        if columns == 3:
            columns = 2  # 两行时将管理与另存、重置与批量应用分别放在一起。
        if columns != self._columns:
            for col in range(len(self.buttons)):
                self.grid.setColumnStretch(col, int(col < columns))
            self.grid.addWidget(self.selector, 0, 0, 1, columns)
            for cell, button in enumerate(self.buttons, start=columns):
                row, col = divmod(cell, columns)
                self.grid.addWidget(button, row, col)
            self.grid.addWidget(self.hint, row + 1, 0, 1, columns)
            self._columns = columns
        # 外层表单按整页宽度估算行高，这里按实际排版宽度给折行说明留够高度。
        height = self.grid.heightForWidth(width)
        if height >= 0 and height != self.minimumHeight():
            self.setMinimumHeight(height)

    def fit_scroll_width(self, minimum, maximum):
        # 下方参数可能撑宽滚动内容。顶部操作只使用视口内的宽度。
        self.setContentsMargins(0, 0, maximum - minimum, 0)
        self._arrange()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and hasattr(self, '_columns'):
            self._arrange()
        return result


class _CurrentExportActions(QWidget):
    """当前模式和仍在后台运行的任务使用各自原有的进度与取消控件。"""

    def __init__(self, options):
        super().__init__()
        self.rows = QGridLayout(self)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setColumnStretch(0, 1)
        self.options = options
        self.pages = []
        self.index = -1

    def add_task(self, actions, *status_widgets):
        index = len(self.pages)
        status = QWidget()
        status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(status)
        row.setContentsMargins(0, 0, 0, 0)
        for widget in status_widgets:
            row.addWidget(widget)
        self.rows.addWidget(status, index, 0)
        self.rows.addWidget(actions, index, 2, Qt.AlignmentFlag.AlignRight)
        self.pages.append((status, actions))

    def currentWidget(self):
        return self.pages[self.index][1]

    def show_tasks(self, current, running):
        if self.index != current:
            self.rows.addWidget(self.options, current, 1, Qt.AlignmentFlag.AlignRight)
            self.index = current
        for index, (status, actions) in enumerate(self.pages):
            visible = index == current or index in running
            status.setVisible(visible)
            actions.setVisible(visible)


class ExportActionBar(QFrame):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setObjectName('BirdStampExportActionBar')
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        self.mode_label = QLabel()
        self.scope = QLabel()
        self.scope.setObjectName('BirdStampExportScope')
        self.scope.setWordWrap(True)
        layout.addWidget(self.mode_label)
        layout.addWidget(self.scope)

        self.options = QWidget()
        options = QHBoxLayout(self.options)
        options.setContentsMargins(0, 0, 0, 0)
        options.addWidget(editor.export_stage_widget)
        self.settings_button = ToggleToolButton('导出设置')
        self.settings_button.setAccessibleName('导出设置')
        self.settings_button.setArrowType(Qt.ArrowType.UpArrow)
        self.settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.settings_button.setToolTip('展开当前输出类型的格式与目录设置')
        options.addWidget(self.settings_button)
        self.settings_popup = ExportSettingsPopup(editor, self, self.options, self.settings_button)
        settings = self.settings_popup.form

        self.output_form = QFormLayout()
        configure_form_layout(self.output_form)
        self.output_form.addRow('输出格式', editor.image_export_group)
        self.collage_format = QComboBox()
        self.collage_format.addItem('PNG', '.png')
        self.collage_format.addItem('JPEG', '.jpg')
        self.output_form.addRow('拼图格式', self.collage_format)
        directory = QHBoxLayout()
        self.directory = QLineEdit()
        self.directory.setReadOnly(True)
        self.directory.setPlaceholderText('导出时选择')
        self.directory.setAccessibleName('默认导出目录')
        self.directory_button = QPushButton('选择…')
        self.directory_button.setAccessibleName('选择默认导出目录')
        self.directory_button.clicked.connect(self._choose_directory)
        directory.addWidget(self.directory, 1)
        directory.addWidget(self.directory_button)
        self.output_form.addRow('默认目录', directory)
        self.directory_row = directory
        settings.addLayout(self.output_form)

        editor.gif_export_panel.setTitle('播放与尺寸')
        editor.video_export_panel.setTitle('画面与编码')
        for group in (editor.gif_export_panel, editor.video_export_panel, editor.dejitter_export_group,
                      editor.seamless_split.output_group):
            settings.addWidget(group)
        self.actions = _CurrentExportActions(self.options)
        layout.addWidget(self.actions, 1)
        self.actions.add_task(editor.image_export_actions, editor.image_export_progress)
        self.actions.add_task(editor.video_export_panel.export_actions, editor.video_export_panel.status_label,
                              editor.video_export_panel.progress)
        dejitter = QWidget()
        row = QHBoxLayout(dejitter)
        row.setContentsMargins(0, 0, 0, 0)
        self.dejitter_cancel = QPushButton()
        self.dejitter_cancel.clicked.connect(editor._cancel_dejitter_task)
        row.addWidget(self.dejitter_cancel)
        row.addWidget(editor.dejitter_export_btn)
        self.actions.add_task(dejitter, editor.dejitter_analysis_progress, editor.dejitter_analysis_complete,
                             editor.dejitter_export_progress, editor.dejitter_export_complete)
        for task in (editor.collage, editor.seamless_split):
            self.actions.add_task(task.actions, task.status, task.progress)
        for primary in (editor.export_batch_btn, editor.video_export_panel.export_button,
                        editor.collage.export_button, editor.seamless_split.export_button):
            primary.setProperty('primary', True)
        self._current_button = self._batch_button = None
        for button in (editor.export_current_btn, editor.export_batch_btn, editor.video_export_panel.export_button,
                       editor.dejitter_preprocess_btn, editor.dejitter_export_btn, editor.collage.export_button,
                       editor.seamless_split.export_current_button, editor.seamless_split.export_button):
            button.installEventFilter(self)
        editor.video_export_panel.busyChanged.connect(self.sync_running_tasks)
        editor.export_tabs.currentChanged.connect(self.sync)
        self.sync()

    def sync(self, *_args):
        e = self.editor
        index = e.export_tabs.currentIndex()
        video = index == 0 and e._is_video_output_selected()
        gif = index == 0 and e._is_gif_output_selected()
        self.mode_label.setText(('导出', '去抖动导出', '拼图导出', '连屏切图导出')[index])
        e.export_stage_widget.setVisible(index == 0)
        target = ('视频' if video else 'GIF' if gif else '图片', '去抖动', '拼图', '连屏切图')[index]
        title = f'{target}导出设置'
        if self.settings_popup.title.text() != title:
            self.settings_popup.title.setText(title)
            self.settings_popup.scroll.verticalScrollBar().setValue(0)
        self.output_form.setRowVisible(e.image_export_group, index == 0 and not video and not gif)
        self.output_form.setRowVisible(self.collage_format, index == 2)
        self.output_form.setRowVisible(self.directory_row, index != 3)
        self.sync_directory()
        e.gif_export_panel.setVisible(gif)
        e.video_export_panel.setVisible(video)
        e.dejitter_export_group.setVisible(index == 1)
        e.seamless_split.output_group.setVisible(index == 3)
        e.export_current_btn.setVisible(not gif)
        if index == 3:
            current, batch, page = e.seamless_split.export_current_button, e.seamless_split.export_button, 4
        elif index == 2:
            current = batch = e.collage.export_button
            page = 3
        elif index == 1:
            current, batch, page = None, e.dejitter_export_btn, 2
        elif video:
            current, batch, page = None, e.video_export_panel.export_button, 1
        else:
            current, batch, page = None if gif else e.export_current_btn, e.export_batch_btn, 0
        self._current_button, self._batch_button = current, batch
        self._active_page = page
        self.sync_running_tasks()
        self.sync_scope(e.photo_list.topLevelItemCount())
        self.sync_shortcuts()

    def sync_running_tasks(self):
        e = self.editor
        running = set()
        if getattr(e, '_image_export_is_busy', False):
            running.add(0)
        if e.video_export_panel._busy:
            running.add(1)
        if (e._sequence_progress_kind is not None and e._sequence_worker is not None
                or e.dejitter_recommendation.task_kind == 'repair'):
            running.add(2)
        if e.collage.worker is not None and e.collage.worker.output is not None:
            running.add(3)
        if e.seamless_split.exporting():
            running.add(4)
        # 运行时由进度条显示实际任务范围，给大字号下的计数和取消按钮留出空间。
        self.scope.setVisible(not running)
        self.actions.show_tasks(self._active_page, running)
        self.sync_dejitter_cancel()

    def sync_dejitter_cancel(self):
        e = self.editor
        button = e.dejitter_preprocess_btn
        checking = e.dejitter_recommendation.task_kind == 'repair' and e._sequence_worker is None
        running = checking or (e._sequence_worker is not None and e._sequence_progress_kind is not None)
        # 选区折叠、滚出视口或切到其他模式时，底栏进度旁仍可取消原任务。
        fallback = running and not button.visibleRegion().contains(button.rect().center())
        self.dejitter_cancel.setVisible(fallback)
        if fallback:
            worker = e.dejitter_recommendation.worker if checking else e._sequence_worker
            self.dejitter_cancel.setText('取消检查' if checking else '取消导出' if e._sequence_exporting else '取消分析')
            self.dejitter_cancel.setEnabled(not worker.isInterruptionRequested())

    def _directory_keys(self):
        index = self.editor.export_tabs.currentIndex()
        if index == 1:
            return ('dejitter',)
        if index == 2:
            return ('collage',)
        if self.editor._is_video_output_selected():
            return ('video',)
        if self.editor._is_gif_output_selected():
            return ('batch',)
        return ('image', 'batch')

    def sync_directory(self):
        keys = self._directory_keys()
        directory = next((p for key in keys if (p := getattr(self.editor, f'_{key}_export_last_output_dir', None))), None)
        self.directory.setText(str(directory or ''))
        self.directory.setToolTip(self.directory.text())
        self.directory.setCursorPosition(len(self.directory.text()))

    def _choose_directory(self):
        e = self.editor
        initial = self.directory.text() or (str(e.current_path.parent) if e.current_path else '')
        keys = self._directory_keys()
        picked = QFileDialog.getExistingDirectory(self.settings_popup, '选择默认导出目录', initial)
        if picked:
            for key in keys:
                setattr(e, f'_{key}_export_last_output_dir', Path(picked))
                e._save_remembered_output_dir(f'last_{key}_output_dir', Path(picked),
                                             workspace_setting=key in ('image', 'batch', 'video'))
            self.sync_directory()

    def sync_scope(self, count):
        e = self.editor
        index = e.export_tabs.currentIndex()
        if index == 3:
            parts = e.seamless_split.count.value()
            label = f'{count} 张照片 × {parts} 片，共 {count * parts} 片'
        elif index == 2:
            label = f'{len(e.collage.paths)} 份素材 · 1 张拼图'
        elif index == 1 or e._is_video_output_selected() or e._is_gif_output_selected():
            label = f'整组 {count} 张照片'
        else:
            label = f'{e._selected_output_suffix().upper()} · 列表共 {count} 张'
        self.scope.setText(label)

    def sync_shortcuts(self):
        e = self.editor
        if not hasattr(e, 'action_export_all'):
            return
        for action, button, fallback in ((e.action_export_current, self._current_button, '导出当前'),
                                         (e.action_export_all, self._batch_button, '导出全部')):
            action.setEnabled(button is not None and button.isEnabled())
            action.setText(button.text() if button is not None else fallback)

    def trigger(self, *, current):
        button = self._current_button if current else self._batch_button
        if button is not None:
            button.click()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.sync_shortcuts()
        elif (event.type() in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Resize, QEvent.Type.Move)
              and watched is self.editor.dejitter_preprocess_btn):
            self.sync_dejitter_cancel()
        return super().eventFilter(watched, event)
