"""GIF 和视频导出参数共用的自适应选项行。"""
from PyQt6.QtCore import QRect, QSize
from PyQt6.QtGui import QResizeEvent
from PyQt6.QtWidgets import QAbstractButton, QLayout, QLayoutItem, QWidget


class _ChoiceLayout(QLayout):
    """按控件首选宽度从左到右排列，空间不足时换行。"""

    _TEXT_CLEARANCE = 16

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(10)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout_items(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._layout_items(rect, apply=True)

    def sizeHint(self) -> QSize:
        width = sum(self._item_size(item).width() for item in self._items)
        width += max(0, len(self._items) - 1) * self.spacing()
        return QSize(width, self.heightForWidth(width))

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(self._item_size(item))
        return size

    def _item_size(self, item: QLayoutItem) -> QSize:
        size = item.sizeHint()
        # Native checkbox styles can paint the final glyph beyond Qt's size hint.
        if isinstance(item.widget(), QAbstractButton):
            return QSize(size.width() + self._TEXT_CLEARANCE, size.height())
        return size

    def _layout_items(self, rect: QRect, *, apply: bool) -> int:
        x = rect.x()
        y = rect.y()
        row_height = 0
        for item in self._items:
            size = self._item_size(item)
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x = rect.x()
                y += row_height + self.spacing()
                row_height = 0
            if apply:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width() + self.spacing()
            row_height = max(row_height, size.height())
        return y - rect.y() + row_height


class ExportChoiceRow(QWidget):
    """导出表单中的原生选项行，首选单行，换行后同步表单行高。"""

    def __init__(self) -> None:
        super().__init__()
        self._choices = _ChoiceLayout(self)

    def add_option(self, widget: QWidget) -> None:
        self._choices.addWidget(widget)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        height = self._choices.heightForWidth(event.size().width())
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)
