"""只在活动主图绘制进度、主体蒙版或对比基准，绝不修改底层成片。"""
from __future__ import annotations

try:
    from PyQt6.QtCore import QObject, QEvent, QRectF, Qt
    from PyQt6.QtGui import QColor, QPen
    from PyQt6.QtWidgets import QApplication, QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit
except ImportError:
    from PyQt5.QtCore import QObject, QEvent, QRectF, Qt
    from PyQt5.QtGui import QColor, QPen
    from PyQt5.QtWidgets import QApplication, QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit

from .photo_edit_controller import source_key

_EVENT = getattr(QEvent, "Type", QEvent)
_BUTTON = getattr(Qt, "MouseButton", Qt)
_KEY = getattr(Qt, "Key", Qt)
_MOD = getattr(Qt, "KeyboardModifier", Qt)


def _x(event):
    return event.position().x() if hasattr(event, "position") else event.pos().x()


class LookOverlay(QObject):
    """复用画布本身的图像矩形，平移缩放时和图像保持配准。"""

    def __init__(self, bridge):
        super().__init__(bridge)
        self.bridge = bridge
        self.section = bridge.sony_section
        self.section.overlay_changed.connect(self.show)
        self.section.viewport_provider = self.viewport
        self.panel = None
        self.layer = {}
        self.fraction = .5
        self.dragging = False
        QApplication.instance().installEventFilter(self)

    @property
    def held(self):
        return self.section.comparison.held

    def viewport(self, source):
        preview = self.bridge.ab.active_panel()
        if source_key(source) != source_key(preview.source_identity_path()):
            return None
        canvas = preview.canvas
        rect = canvas._display_rect()
        if rect is None or rect.isEmpty() or not canvas.isVisible():
            return None
        visible = rect.intersected(QRectF(canvas.contentsRect()))
        if visible.isEmpty():
            return None
        ratios = ((visible.left() - rect.left()) / rect.width(), (visible.top() - rect.top()) / rect.height(),
                  (visible.right() - rect.left()) / rect.width(), (visible.bottom() - rect.top()) / rect.height())
        return tuple(min(1., max(0., v)) for v in ratios)

    def clear(self, preview=None):
        if self.panel is None or preview is not None and self.panel is not preview:
            return
        canvas = self.panel.canvas
        canvas.look_overlay = None
        canvas.update()
        self.panel = None
        self.layer = {}
        self.dragging = False

    def show(self, source, layer):
        self.clear()
        panel = self.bridge.ab.active_panel()
        if (not layer or self.bridge._suspended or source_key(source) != source_key(panel.source_identity_path())
                or not self.section.preview_check.isChecked()):
            return
        self.panel = panel
        self.layer = layer
        panel.canvas.look_overlay = self
        panel.canvas.update()

    def paint(self, painter, rect, content):
        painter.save()
        try:
            visible = rect.intersected(QRectF(content))
            painter.setClipRect(visible)
            if "partial" in self.layer:
                image, (x, y, r, b), (w, h) = self.layer["partial"]
                sx, sy = rect.width() / w, rect.height() / h
                target = QRectF(rect.x() + sx*x, rect.y() + sy*y, sx*(r-x), sy*(b-y))
                # 降噪裁片与上一帧的亮度可能不同。每次重绘都检查覆盖范围，避免平移或缩放后露出接缝。
                denoise = self.layer.get("denoise")
                eps = 1e-6  # 只容忍坐标换算的浮点误差，不扩大实际绘制范围。
                if denoise and not target.adjusted(-eps, -eps, eps, eps).contains(visible):
                    return
                painter.drawImage(target, image)
                if not denoise:
                    painter.setPen(QPen(QColor(255, 255, 255, 170), 1))
                    painter.drawRect(target)
            elif "hover" in self.layer:
                painter.drawImage(rect, self.layer["hover"])
            elif "mask" in self.layer:
                painter.drawImage(rect, self.layer["mask"])
            elif "reference" in self.layer:
                if self.held:
                    painter.drawImage(rect, self.layer["reference"])
                elif self.layer["split"]:
                    x = content.x() + content.width() * self.fraction
                    painter.save()
                    painter.setClipRect(QRectF(content.x(), content.y(), x - content.x(), content.height()))
                    painter.drawImage(rect, self.layer["reference"])
                    painter.restore()
                    for width, color in ((3, QColor(0, 0, 0, 160)), (1, QColor(255, 255, 255))):
                        painter.setPen(QPen(color, width))
                        painter.drawLine(round(x), content.top(), round(x), content.bottom())
                    painter.setBrush(QColor(25, 25, 25, 185))
                    painter.drawEllipse(round(x) - 10, content.center().y() - 10, 20, 20)
                    painter.drawText(round(x) - 10, content.center().y() - 10, 20, 20,
                                     int(getattr(Qt, "AlignmentFlag", Qt).AlignCenter), "↔")
        finally:
            painter.restore()

    def _mouse(self, event, canvas):
        rect = canvas.contentsRect()
        x = _x(event) - rect.left()
        if event.type() == _EVENT.MouseButtonPress:
            if event.button() != _BUTTON.LeftButton or abs(x - self.fraction * rect.width()) > 9:
                return False
            self.dragging = True
        elif not self.dragging:
            return False
        self.fraction = min(.99, max(.01, x / max(1, rect.width())))
        if event.type() == _EVENT.MouseButtonRelease:
            self.dragging = False
        canvas.update()
        return True

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (_EVENT.ApplicationDeactivate, _EVENT.WindowDeactivate, _EVENT.FocusOut):
            if self.held:
                self.section.comparison.hold(False)
            if kind != _EVENT.FocusOut:
                self.dragging = False
        if (kind in (_EVENT.MouseButtonPress, _EVENT.MouseMove, _EVENT.MouseButtonRelease) and self.panel
                and obj is self.panel.canvas and self.layer.get("split") and not self.held):
            return self._mouse(event, obj)
        if kind not in (_EVENT.KeyPress, _EVENT.KeyRelease) or event.key() != _KEY.Key_Backslash:
            return False
        if kind == _EVENT.KeyRelease and self.held:
            if not event.isAutoRepeat():
                self.section.comparison.hold(False)
            return True
        if (kind != _EVENT.KeyPress or event.modifiers() != _MOD.NoModifier or not self.section.isVisible()
                or QApplication.activeWindow() is not self.section.window() or self.bridge._suspended
                or isinstance(QApplication.focusWidget(), (QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit))):
            return False
        if not event.isAutoRepeat() and self.section.comparison.available():
            self.section.comparison.hold(True)
        return self.held
