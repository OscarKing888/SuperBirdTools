"""照片列表的编辑、显示和数据库操作。"""
from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtGui import QAction, QIcon, QKeySequence
from PyQt6.QtWidgets import QBoxLayout, QSizePolicy, QToolBar, QWidget

from app_common.toggle_button import TOGGLE_CHECKED_STYLE
from .editor_photo_icons import PhotoToolIcon


class PhotoListToolBar(QWidget):
    def __init__(self, editor, photo_list, db_section):
        super().__init__()
        self.setAccessibleName('照片列表操作')
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(3)
        self.row.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.edit_tools = self._group('照片操作')
        self.view_tools = self._group('显示和数据库')
        self._add(self.edit_tools, '添加照片', 'add-photo', editor._pick_files)
        self._add(self.edit_tools, '添加目录', 'add-folder', editor._pick_directory)
        self._add(self.edit_tools, photo_list.remove_selected_action, 'remove',
                  hint='从列表移除选中照片，保留原文件。')
        self._add(self.edit_tools, photo_list.refresh_metadata_action, 'refresh')
        self._add(self.edit_tools, '清空照片列表', 'clear', editor._clear_photos,
                  hint='从列表移除全部照片，保留原文件。')
        self._add(self.view_tools, '显示小缩略图', 'thumbnails',
                  photo_list.set_row_thumbnails, toggle=True)
        self._add(self.view_tools, '显示详细列', 'columns',
                  photo_list.set_detail_columns, toggle=True)
        self._add(self.view_tools, '关联 report.db…', 'link-db', editor._pick_report_db)
        manage = self._add(self.view_tools, '管理已关联的数据库', 'databases',
                           db_section.setVisible, toggle=True)
        manage.toggled.connect(db_section.set_expanded)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def _group(self, name):
        bar = QToolBar(name, self)
        bar.setAccessibleName(name)
        bar.setMovable(False)
        bar.setIconSize(QSize(18, 18))
        bar.setStyleSheet(TOGGLE_CHECKED_STYLE)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        bar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.row.addWidget(bar, 0, Qt.AlignmentFlag.AlignLeft)
        return bar

    def _add(self, bar, label, icon_name, slot=None, *, toggle=False, hint=''):
        if isinstance(label, QAction):
            action = label
        else:
            action = QAction(label, bar)
            action.setCheckable(toggle)
            (action.toggled if toggle else action.triggered).connect(slot)
        action.setIcon(QIcon(PhotoToolIcon(icon_name)))
        bar.addAction(action)
        button = bar.widgetForAction(action)
        button.setAccessibleName(action.text())
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        key = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        title = f'{action.text()}（{key}）' if key else action.text()
        button.setToolTip(f'{title}\n{hint}' if hint else title)
        return action

    def _arrange(self):
        available = self.contentsRect().width()
        needed = self.edit_tools.sizeHint().width() + self.view_tools.sizeHint().width() + self.row.spacing()
        direction = QBoxLayout.Direction.TopToBottom if available < needed else QBoxLayout.Direction.LeftToRight
        if self.row.direction() != direction:
            self.row.setDirection(direction)
            self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and hasattr(self, 'view_tools'):
            self._arrange()
        return result
