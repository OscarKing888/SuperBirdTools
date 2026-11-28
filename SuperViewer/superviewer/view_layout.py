"""主窗口看图分栏和工具栏入口。"""
from __future__ import annotations

from app_common.triangle_toggle_splitter import TriangleToggleSplitter
from .file_context_menu import menu_icon
from .qt_compat import QSize, QSizePolicy, Qt, QWidget, _Horizontal

try:
    from PyQt6.QtCore import QEvent
except ImportError:
    from PyQt5.QtCore import QEvent

_EVENTS = getattr(QEvent, "Type", QEvent)
_POLICY = getattr(QSizePolicy, "Policy", QSizePolicy)
_NORMAL_FILE_WIDTH = 520
_COMPARE_FILE_WIDTH = 260


def add_layout_toolbar(window, apply_default_layout, apply_selection_layout) -> None:
    toolbar = window.addToolBar("布局")
    toolbar.setObjectName("viewLayoutToolBar")
    toolbar.setMovable(False)
    toolbar.setIconSize(QSize(20, 20))
    toolbar.setToolButtonStyle(getattr(Qt, "ToolButtonStyle", Qt).ToolButtonTextBesideIcon)
    spacer = QWidget(toolbar)
    spacer.setSizePolicy(_POLICY.Expanding, _POLICY.Preferred)
    toolbar.addWidget(spacer)
    for label, icon, tip, callback in (
        ("默认布局", "folder", "展开目录树，显示三列缩略图，剩余宽度留给预览", apply_default_layout),
        ("选图模式", "view_layout", "收起目录树，显示三列缩略图、单图预览和最窄详情栏", apply_selection_layout),
    ):
        action = toolbar.addAction(menu_icon(icon), label)
        action.setToolTip(tip)
        action.triggered.connect(callback)
        button = toolbar.widgetForAction(action)
        button.setAccessibleName(label)
        button.setFocusPolicy(getattr(Qt, "FocusPolicy", Qt).StrongFocus)


class ViewerMainSplitter(TriangleToggleSplitter):
    """在窗口可用宽度内排列目录、缩略图、预览和详情四栏。"""

    def __init__(self):
        super().__init__(_Horizontal)
        self._preferred_file_width = _NORMAL_FILE_WIDTH
        self.splitterMoved.connect(self._fit_panes)
        self.stateChanged.connect(self._fit_panes)

    def set_compare_mode(self, enabled: bool) -> None:
        self._preferred_file_width = _COMPARE_FILE_WIDTH if enabled else _NORMAL_FILE_WIDTH
        if self.isVisible():
            self._fit_panes()
        else:
            self.widget(1).setMinimumWidth(self._preferred_file_width)

    def event(self, event):
        result = super().event(event)
        if event.type() in (_EVENTS.Resize, _EVENTS.Show, _EVENTS.LayoutRequest):
            self._fit_panes()
        return result

    def _fit_panes(self) -> None:
        if self.count() != 4 or not self.isVisible():
            return
        sizes = self.sizes()
        room = sum(sizes)
        if sizes[3]:
            room -= self.widget(3).minimumWidth()
        files, preview = self.widget(1), self.widget(2)
        hint = preview.minimumSizeHint().width()
        # 窄窗口让缩略图和预览共用剩余宽度，避免过宽的列表越过分隔条截获预览上的滚轮。
        reserve = min(hint, room // 2 if sizes[1] else room)
        file_min = max(1, min(self._preferred_file_width, room - (reserve if sizes[2] else 0)))
        # 目录树展开时从预览侧腾出位置，让两个预设在窄窗下也能使用相同的缩略图宽度。
        directory_min = self.widget(0).minimumWidth() if sizes[0] else 0
        reserve = min(reserve, room - directory_min - (file_min if sizes[1] else 0))
        preview_min = max(1, reserve) if sizes[2] and reserve < hint else 0
        if files.minimumWidth() != file_min:
            files.setMinimumWidth(file_min)
        if preview.minimumWidth() != preview_min:
            preview.setMinimumWidth(preview_min)

    def apply_view_layout(self, grid_width: int, *, show_directory: bool) -> None:
        directory_width = self.widget(0).minimumWidth() if show_directory else 0
        thumb_width = max(_NORMAL_FILE_WIDTH, grid_width)
        info_width = self.widget(3).minimumWidth()
        # 仅预览栏随窗口伸缩，两种布局共用缩略图和详情的目标宽度。
        preview_width = max(1, sum(self.sizes()) - directory_width - thumb_width - info_width)
        self.setStretchFactor(2, 1)
        self.restore_panel_state({"sizes": [directory_width, thumb_width, preview_width, info_width]})
        self.stateChanged.emit()
