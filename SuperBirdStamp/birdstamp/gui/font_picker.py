"""模板、照片与拼图共用的字体选择器。"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import PureWindowsPath

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication

from app_common.filterable_combo import FilterableComboBox
from birdstamp.gui.editor_utils import DEFAULT_TEMPLATE_FONT_TYPE, normalize_template_font_type
from birdstamp.gui.font_preview import FontPreviewDelegate
from birdstamp.render.font_catalog import installed_font_choices, split_font_face

_AUTO = ("自动（系统默认）", DEFAULT_TEMPLATE_FONT_TYPE)


class _FontCatalog(QThread):
    """应用持有扫描线程和最近的完整目录，面板关闭后无需等待或接收结果。"""

    updated = pyqtSignal()

    def __init__(self, app):
        super().__init__(app)
        self.setObjectName("birdstampFontCatalog")
        self.choices = None
        self._result = None
        self._busy = False
        self._rescan = False
        self._closing = False
        self.finished.connect(self._publish)
        app.fontDatabaseChanged.connect(self._invalidate)
        app.aboutToQuit.connect(self.shutdown)
        app.destroyed.connect(self.shutdown)

    def ensure_loaded(self):
        if self.choices is None and not self._busy and not self._closing:
            self._start_scan()

    def _start_scan(self):
        self._busy = True
        self.start()

    def _invalidate(self):
        if self._closing:
            return
        if self._busy:
            self._rescan = True
        elif self.choices is not None:
            self._start_scan()

    def run(self):
        try:
            self._result = (_AUTO, *installed_font_choices(self.isInterruptionRequested))
        except Exception:
            logging.getLogger(__name__).exception("读取系统字体目录失败")
            self._result = None

    def _publish(self):
        self._busy = False
        if self._closing:
            return
        if self._result is not None:
            self.choices = self._result
        self.updated.emit()
        if self._rescan:
            self._rescan = False
            self._start_scan()

    def shutdown(self):
        self._closing = True
        self.requestInterruption()
        self.wait()


def _application_catalog() -> _FontCatalog:
    app = QApplication.instance()
    catalog = app.findChild(_FontCatalog, "birdstampFontCatalog", Qt.FindChildOption.FindDirectChildrenOnly)
    return catalog if catalog is not None else _FontCatalog(app)


class _FontModel(QAbstractListModel):
    """目录共享；来自旧模板、尚未找到的字体仅存在于当前选择器。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.choices = (_AUTO,)
        self.row_by_key = {_AUTO[1]: 0}
        self.saved = None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.choices) + int(self.saved is not None)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (
            Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.UserRole, Qt.ItemDataRole.ToolTipRole,
        ):
            return None
        row = index.row()
        if row == len(self.choices) and self.saved is not None:
            key = self.saved
            path, face = split_font_face(key)
            name = PureWindowsPath(path).name or key
            label = f"{name} [{face}]" if face else name
        elif 0 <= row < len(self.choices):
            label, key = self.choices[row]
        else:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return label
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{label}\n{split_font_face(key)[0]}" if key != _AUTO[1] else label
        return key

    def replace(self, choices, selected):
        self.beginResetModel()
        self.choices = choices
        self.row_by_key = {key: row for row, (_, key) in enumerate(choices)}
        self.saved = selected if selected not in self.row_by_key else None
        self.endResetModel()

    def row_for(self, value):
        row = self.row_by_key.get(value)
        saved = value if row is None else None
        if self.saved != saved:
            self.beginResetModel()
            self.saved = saved
            self.endResetModel()
        return len(self.choices) if row is None else row


class FontPicker(FilterableComboBox):
    def __init__(self, parent=None, *, preview_text: Callable[[], str] | None = None):
        super().__init__(parent)
        self._preview_text = preview_text
        self._preview = FontPreviewDelegate(self)
        self._fonts = _FontModel(self)
        self.setModel(self._fonts)
        self.setSizeAdjustPolicy(self.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        self.setMaxVisibleItems(18)
        self._catalog = _application_catalog()
        self._catalog.updated.connect(self._apply_catalog)
        self.popupAboutToShow.connect(self._request_fonts)
        if self._catalog.choices is not None:
            self._apply_catalog()

    def showEvent(self, event):
        super().showEvent(event)
        self._request_fonts()

    def showPopup(self):
        self._sync_preview_text()
        super().showPopup()
        view = self._filter_popup_list
        view.setItemDelegate(self._preview)
        self._preview.updated.connect(view.viewport().update)
        view.scrollTo(view.currentIndex())

    def _sync_preview_text(self):
        if self._preview_text is not None:
            self._preview.set_text(self._preview_text())

    def _request_fonts(self):
        if self._catalog.choices is None:
            self.setFilterPlaceholderText("正在读取字体，可输入名称搜索")
            self.setFilterEmptyText("正在读取字体…")
            self._catalog.ensure_loaded()

    def set_font_type(self, value):
        self.setCurrentIndex(self._fonts.row_for(normalize_template_font_type(value)))
        self.setToolTip(self.currentData(Qt.ItemDataRole.ToolTipRole))
        if self._filter_popup_list is not None:
            self._sync_preview_text()

    def initStyleOption(self, option):
        super().initStyleOption(option)
        # 表单只显示首选名称；展开后仍能看到、搜索另一种语言的全名。
        option.currentText = option.currentText.partition(" / ")[0]

    def _apply_catalog(self):
        choices = self._catalog.choices
        if choices is None:
            self.setFilterEmptyText("字体读取失败，重新展开可重试")
            self.setFilterPlaceholderText("字体读取失败，重新展开可重试")
            return
        selected = normalize_template_font_type(self.currentData())
        self._preview.invalidate()
        self._fonts.replace(choices, selected)
        self.set_font_type(selected)
        self.setFilterPlaceholderText("搜索字体名称或文件名")
        self.setFilterEmptyText("无匹配结果")
