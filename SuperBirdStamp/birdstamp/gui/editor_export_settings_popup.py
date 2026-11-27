"""窗口内的导出设置浮层，锚定底栏并沿用编辑器的焦点和主题。"""
from PyQt6.QtCore import QEvent, QPoint, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QScrollArea, QStyle, QToolButton,
    QVBoxLayout, QWidget,
)


class ExportSettingsPopup(QFrame):
    def __init__(self, editor, bar, options, button):
        super().__init__(editor.centralWidget())
        self.bar = bar
        self.options = options
        self.button = button
        self.setObjectName('BirdStampExportSettingsPopup')
        self.setAccessibleName('导出设置')
        self.setAutoFillBackground(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(14)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 82))
        self.setGraphicsEffect(shadow)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 10)
        outer.setSpacing(6)
        header = QHBoxLayout()
        self.title = QLabel('导出设置')
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        header.addWidget(self.title, 1)
        self.close_button = QToolButton()
        self.close_button.setAutoRaise(True)
        self.close_button.setText('×')
        self.close_button.setAccessibleName('关闭导出设置')
        self.close_button.setToolTip('关闭导出设置（Esc）')
        self.close_button.clicked.connect(self.dismiss)
        header.addWidget(self.close_button)
        outer.addLayout(header)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setWidgetResizable(True)
        self.body = QWidget()
        self.body.setObjectName('BirdStampExportSettingsForm')
        self.form = QVBoxLayout(self.body)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.body)
        outer.addWidget(self.scroll)
        self._placement_timer = QTimer(self)
        self._placement_timer.setSingleShot(True)
        self._placement_timer.timeout.connect(self.place)
        self.hide()
        button.toggled.connect(self._toggle)

    def _toggle(self, opened):
        if opened:
            self.place()
            self.show()
            self.raise_()
            self.close_button.setFocus(Qt.FocusReason.PopupFocusReason)
        else:
            self.hide()

    def dismiss(self):
        self.button.setChecked(False)
        self.button.setFocus(Qt.FocusReason.PopupFocusReason)

    def place(self):
        host = self.parentWidget()
        bounds = host.rect().adjusted(8, 6, -8, -6)
        bottom = self.bar.mapTo(host, QPoint()).y() - 6
        margins = self.layout().contentsMargins()
        frame = self.frameWidth() * 2
        sides = margins.left() + margins.right() + frame
        preferred = self.form.sizeHint()
        # Use the visible form's unwrapped width before asking it to fit the window.
        width = min(bounds.width(), max(368, self.fontMetrics().horizontalAdvance('宽') * 26,
                                        preferred.width() + sides))
        content_height = self.form.totalHeightForWidth(max(1, width - sides))
        if content_height < 0:
            content_height = preferred.height()
        height = (content_height + margins.top() + margins.bottom() + frame
                  + self.layout().itemAt(0).sizeHint().height() + self.layout().spacing())
        available_height = max(1, bottom - bounds.top())
        if height > available_height:
            height = available_height
            scroll_bar = self.scroll.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
            width = min(bounds.width(), width + scroll_bar)
        anchor = self.button.mapTo(host, self.button.rect().center()).x()
        left = max(bounds.left(), min(anchor - width // 2, bounds.right() + 1 - width))
        self.setGeometry(left, bottom - height, width, height)

    def showEvent(self, event):
        super().showEvent(event)
        QApplication.instance().installEventFilter(self)
        self._placement_timer.start(0)

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self._placement_timer.stop()
        self.button.setChecked(False)
        super().hideEvent(event)

    def focusNextPrevChild(self, forward):
        current = QApplication.focusWidget()
        if not current or not self.isAncestorOf(current):
            return super().focusNextPrevChild(forward)
        reason = Qt.FocusReason.TabFocusReason if forward else Qt.FocusReason.BacktabFocusReason
        candidate = current
        while True:
            candidate = candidate.nextInFocusChain() if forward else candidate.previousInFocusChain()
            if candidate is current:
                return False
            if (self.isAncestorOf(candidate) and candidate.isVisibleTo(self) and candidate.isEnabled()
                    and candidate.focusPolicy() & Qt.FocusPolicy.TabFocus and candidate.focusProxy() is not current):
                candidate.setFocus(reason)
                return True

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.Type.Resize, QEvent.Type.Move):
            if watched in (self.parentWidget(), self.bar, self.options, self.button):
                self.place()
        elif kind == QEvent.Type.LayoutRequest:
            if watched in (self.parentWidget(), self.bar, self.body) and not self._placement_timer.isActive():
                self._placement_timer.start(0)
        elif kind in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
            # Combo menus and native directory dialogs own their clicks and Escape first.
            if QApplication.activePopupWidget() or QApplication.activeModalWidget():
                return False
            if not isinstance(watched, QWidget):
                return False
            if kind == QEvent.Type.MouseButtonPress:
                if not (self.isAncestorOf(watched) or watched is self or
                        self.options.isAncestorOf(watched) or watched is self.options):
                    self.button.setChecked(False)
            elif watched.window() is self.window() and event.key() == Qt.Key.Key_Escape:
                event.accept()
                if kind == QEvent.Type.KeyPress:
                    self.dismiss()
                return True
        return False
