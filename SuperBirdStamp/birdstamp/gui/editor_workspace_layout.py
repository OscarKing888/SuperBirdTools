"""主窗口的视图偏好，独立于照片工作区和 A/B 视野。"""
from PyQt6.QtCore import Qt, QTimer
from app_common.triangle_toggle_splitter import TriangleToggleSplitter


class EditorWorkspaceSplitter(TriangleToggleSplitter):
    def __init__(self, editor):
        super().__init__(Qt.Orientation.Horizontal, editor)
        self.editor = editor
        saved = editor._load_editor_export_state_value('workspace_sidebars')
        self.manual = {}
        for side, default in (('photos', 232), ('settings', 354)):
            data = saved.get(side) if isinstance(saved, dict) else None
            data = data if isinstance(data, dict) else {}
            width = data.get('width')
            self.manual[side] = {
                'width': width if type(width) is int and width > 1 else default,
                'visible': data.get('visible') is not False,
            }
        self._compare = False
        self._temporary = False
        self._compare_overrides = set()
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(200)
        self._save_timer.timeout.connect(self.save_preferences)
        self.splitterMoved.connect(self._record_drag)

    def configure(self):
        self.setCollapsible(1, False)
        self.set_handle_toggle_target(1, 0)
        self.set_handle_toggle_target(2, 2)
        for index in range(3):
            self.setStretchFactor(index, int(index == 1))
        self._apply_sizes()

    def _narrow(self):
        return self.width() < 2 * max(330, self.fontMetrics().height() * 18) + sum(
            pane['width'] for pane in self.manual.values()) + 2 * self.handleWidth()

    def _apply_sizes(self):
        if self.count() != 3:
            return
        temporary = self._compare and self._narrow()
        if temporary != self._temporary:
            self._compare_overrides.clear()
            self._temporary = temporary
        photos, settings = self.manual['photos'], self.manual['settings']
        left_visible = photos['visible'] and (not temporary or 0 in self._compare_overrides)
        right_visible = settings['visible'] or (temporary and 2 not in self._compare_overrides)
        left = photos['width'] if left_visible else 0
        right = settings['width'] if right_visible else 0
        available = self.width() - 2 * self.handleWidth()
        self.setSizes([left, max(1, available - left - right), right])

    def set_comparing(self, enabled):
        if self._compare != bool(enabled):
            self._compare = bool(enabled)
            self._apply_sizes()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_sizes()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.count() == 3 and event.oldSize().width() != self.width():
            self._apply_sizes()

    def _record_drag(self, _position, handle):
        index = 0 if handle == 1 else 2
        pane = self.manual['photos' if index == 0 else 'settings']
        width = self.sizes()[index]
        if self._temporary:
            self._compare_overrides.add(index)
        pane['visible'] = width > 1
        if width > 1:
            pane['width'] = width
        self._save_timer.start()

    def toggle_panel_for_handle(self, handle):
        index = self.target_panel_index_for_handle(handle)
        if index not in (0, 2):
            return
        self.set_panel_visible(index, self.is_panel_collapsed(index))

    def set_panel_visible(self, index, visible):
        sizes = self.sizes()
        if (sizes[index] > 1) == visible:
            return
        pane = self.manual['photos' if index == 0 else 'settings']
        if sizes[index] > 1:
            pane['width'] = sizes[index]
        pane['visible'] = visible
        if self._temporary:
            self._compare_overrides.add(index)
        width = pane['width'] if visible else 0
        sizes[1] = max(1, sizes[1] + sizes[index] - width)
        sizes[index] = width
        self.setSizes(sizes)
        self._refresh_handles()
        self._save_timer.start()

    def save_preferences(self):
        self._save_timer.stop()
        self.editor._save_editor_export_state_value('workspace_sidebars', self.manual)

    def flush_preferences(self):
        if self._save_timer.isActive():
            self.save_preferences()
