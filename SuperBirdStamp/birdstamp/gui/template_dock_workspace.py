"""模板管理器的本机面板布局。模板列表常驻，两块编辑内容交给 Qt 停靠。"""
from base64 import b64decode, b64encode

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDockWidget, QMainWindow, QMenu, QSplitter


class TemplateDockWorkspace(QSplitter):
    _STATE_VERSION = 1
    _LIST_WIDTH = 160

    def __init__(self, navigation, preview, editor, saved_layout=None):
        super().__init__(Qt.Orientation.Horizontal)
        self.setChildrenCollapsible(False)
        self.addWidget(navigation)
        self.host = QMainWindow(flags=Qt.WindowType.Widget)
        self.host.setDockOptions(QMainWindow.DockOption.AllowNestedDocks | QMainWindow.DockOption.AllowTabbedDocks)
        self.addWidget(self.host)
        self.setStretchFactor(0, 0)
        self.setStretchFactor(1, 1)

        self.preview_dock = self._dock('TemplatePreviewDock', '预览编辑', preview)
        self.editor_dock = self._dock('TemplatePropertiesDock', '当前模板编辑', editor)
        self.host.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.preview_dock)
        self.host.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.editor_dock)

        self.menu = QMenu('布局', self)
        for dock in (self.preview_dock, self.editor_dock):
            self.menu.addAction(dock.toggleViewAction())
        self.menu.addSeparator()
        self.menu.addAction('恢复默认布局', self.reset_layout)

        saved = saved_layout if isinstance(saved_layout, dict) else {}
        width = saved.get('list_width')
        self._list_width = width if type(width) is int and 0 < width <= navigation.maximumWidth() else self._LIST_WIDTH
        try:
            self._saved_docks = b64decode(saved.get('docks', ''), validate=True)
        except (TypeError, ValueError):
            self._saved_docks = b''

    def _dock(self, name, title, widget):
        dock = QDockWidget(title, self.host)
        # Qt 用稳定的 objectName 恢复相对位置、叠放、浮窗几何与显隐。
        dock.setObjectName(name)
        dock.setWidget(widget)
        return dock

    def _size_list(self):
        self.setSizes([self._list_width, max(1, self.width() - self._list_width - self.handleWidth())])

    def reset_layout(self):
        for dock in (self.preview_dock, self.editor_dock):
            if dock.isFloating():
                dock.setFloating(False)
            self.host.removeDockWidget(dock)
        self.host.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.preview_dock)
        self.host.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.editor_dock)
        self.preview_dock.show()
        self.editor_dock.show()
        self._list_width = self._LIST_WIDTH
        self._size_list()
        width = self.host.width()
        self.host.resizeDocks([self.preview_dock, self.editor_dock], [width*3//5, width*2//5],
                              Qt.Orientation.Horizontal)

    def showEvent(self, event):
        super().showEvent(event)
        self._size_list()
        if not self._saved_docks or not self.host.restoreState(self._saved_docks, self._STATE_VERSION):
            self.reset_layout()
        self._saved_docks = None

    def hideEvent(self, event):
        # 浮动的 QDockWidget 是单独的窗口，先记下用户布局，再随模板管理器收起。
        self._list_width = self.sizes()[0]
        self._saved_docks = self.host.saveState(self._STATE_VERSION)
        for dock in (self.preview_dock, self.editor_dock):
            if dock.isFloating():
                dock.hide()
        super().hideEvent(event)

    def saved_layout(self):
        state = self._saved_docks if self._saved_docks is not None else self.host.saveState(self._STATE_VERSION)
        return {'list_width': self._list_width if self._saved_docks is not None else self.sizes()[0],
                'docks': b64encode(bytes(state)).decode('ascii')}
