"""三栏工作区的导出设置与常驻操作。"""
from pathlib import Path

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from .editor_collapsible import CollapsibleSection


class _CurrentExportActions(QWidget):
    """当前模式和仍在后台运行的任务使用各自原有的进度与取消控件。"""

    def __init__(self):
        super().__init__()
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.pages = []
        self.index = 0

    def addWidget(self, widget):
        self.pages.append(widget)
        self.rows.addWidget(widget)

    def currentWidget(self):
        return self.pages[self.index]

    def show_tasks(self, current, running):
        self.index = current
        for index, page in enumerate(self.pages):
            page.setVisible(index == current or index in running)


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
        self.scope.setWordWrap(True)
        layout.addWidget(self.mode_label)
        layout.addWidget(editor.export_stage_widget)
        layout.addWidget(self.scope, 1)

        self.settings_section = CollapsibleSection('导出设置', expanded=False)
        settings = QVBoxLayout(self.settings_section.body)
        for group in (editor.image_export_group, editor.video_export_panel, editor.dejitter_export_group):
            settings.addWidget(group)

        self.output_form = QFormLayout()
        self.output_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.collage_format = QComboBox()
        self.collage_format.addItem('PNG', '.png')
        self.collage_format.addItem('JPEG', '.jpg')
        self.output_form.addRow('拼图格式', self.collage_format)
        directory = QHBoxLayout()
        self.directory = QLineEdit()
        self.directory.setReadOnly(True)
        self.directory.setPlaceholderText('导出时选择')
        self.directory.setAccessibleName('默认导出目录')
        browse = QPushButton('选择…')
        browse.clicked.connect(self._choose_directory)
        directory.addWidget(self.directory, 1)
        directory.addWidget(browse)
        self.output_form.addRow('默认目录', directory)
        settings.addLayout(self.output_form)

        self.actions = _CurrentExportActions()
        layout.addWidget(self.actions, 2)
        image = QWidget()
        row = QHBoxLayout(image)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(editor.image_export_progress, 1)
        row.addWidget(editor.image_export_actions)
        self.actions.addWidget(image)
        video = QWidget()
        row = QHBoxLayout(video)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(editor.video_export_panel.status_label, 1)
        row.addWidget(editor.video_export_panel.export_actions)
        self.actions.addWidget(video)

        dejitter = QWidget()
        row = QHBoxLayout(dejitter)
        row.setContentsMargins(0, 0, 0, 0)
        for widget in (editor.dejitter_analysis_progress, editor.dejitter_analysis_complete,
                       editor.dejitter_export_progress, editor.dejitter_export_complete,
                       editor.dejitter_preprocess_btn, editor.dejitter_export_btn):
            row.addWidget(widget)
        self.actions.addWidget(dejitter)
        self.actions.addWidget(editor.collage.actions)
        self.actions.addWidget(editor.seamless_split.actions)
        self._current_button = self._batch_button = None
        for button in (editor.export_current_btn, editor.export_batch_btn, editor.video_export_panel.export_button,
                       editor.dejitter_export_btn, editor.collage.export_button,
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
        self.settings_section.setVisible(index != 3)
        self.output_form.setRowVisible(self.collage_format, index == 2)
        self.sync_directory()
        e.image_export_group.setVisible(index == 0 and not video)
        e.video_export_panel.setVisible(video)
        e.dejitter_export_group.setVisible(index == 1)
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
        if e.video_export_panel._busy:
            running.add(1)
        if e._sequence_progress_kind is not None and e._sequence_worker is not None:
            running.add(2)
        if e.collage.worker is not None and e.collage.worker.output is not None:
            running.add(3)
        if e.seamless_split.exporting():
            running.add(4)
        self.actions.show_tasks(self._active_page, running)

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
        picked = QFileDialog.getExistingDirectory(self, '选择默认导出目录', initial)
        if picked:
            for key in self._directory_keys():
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
        return super().eventFilter(watched, event)
