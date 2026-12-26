"""同一次全幅显影的四种临时对照。只读取工作目录，不切换活动配方或主图。"""
from __future__ import annotations

from functools import partial
from pathlib import Path

import numpy as np

try:
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QPainter
    from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
except ImportError:
    from PyQt5.QtCore import QPointF, QRectF, Qt
    from PyQt5.QtGui import QPainter
    from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app_common.image_processing_types import check_cancelled
from .sony_look_gallery import _base
from .sony_look_strength import brand_rows
from .sony_look_task import preview_image, result_is_current
from .sony_look_worker import _apply_layer

_LABELS = ("原始显影", "仅 LUT", "仅 PP 模拟", "PP + LUT")
_KEY = getattr(Qt, "Key", Qt)
_LEFT = getattr(Qt, "MouseButton", Qt).LeftButton


def comparison_frames(folder, key, strength, current, stop):
    """按实际强度独立计算仅 LUT 分支，另三格读取相同预览端点。"""
    check_cancelled(stop)
    if not result_is_current(folder):
        raise ValueError("底图已变化，请重新预览后对照")
    styled, alpha, adaptive = _base(folder)
    source = np.load(folder / "pp-base.npy", mmap_mode="r", allow_pickle=False) if key.layers.active_pp else styled
    if source.shape != styled.shape or source.dtype != np.uint16:
        raise ValueError("PP 底图无效，请重新预览")

    def display(pixels):
        bands = brand_rows(pixels, None, 100, display=True, adaptive=adaptive, cancelled=stop)
        return preview_image(bands, pixels.shape[1], pixels.shape[0])

    original = display(source)
    pp_only = display(styled) if key.layers.active_pp else original
    lut_only = original
    if key.brand_lut and strength:
        lut_only = display(_apply_layer(source, key.brand_lut, strength, adaptive, stop,
                                        layers=key.layers, alpha=alpha)) if key.layers.active_pp else current
    return original, lut_only, pp_only, current


def _position(event):
    return event.position() if hasattr(event, "position") else QPointF(event.pos())


class ComparisonCanvas(QWidget):
    """四格共用一组源像素中心坐标和倍率，拖动时无需重新显影。"""
    def __init__(self, parent):
        super().__init__(parent)
        self.frames = ()
        self.center = QPointF()
        self.scale = None
        self.drag = None
        self.setFocusPolicy(getattr(Qt, "FocusPolicy", Qt).StrongFocus)
        self.setAccessibleName("四图同步缩放对照")
        self.setMinimumSize(280, 180)

    def set_frames(self, frames):
        reset = not frames or not self.frames or frames[0].size() != self.frames[0].size()
        self.frames = frames
        if reset:
            self.fit()
        self.update()

    def fit(self):
        self.scale = self.drag = None
        if self.frames:
            self.center = QPointF(self.frames[0].width()/2, self.frames[0].height()/2)
        self.update()

    def _cell(self, index):
        w, h = self.width() // 2, self.height() // 2
        top = self.fontMetrics().height() + 8
        return QRectF(index % 2 * w + 2, index // 2 * h + top, w - 4, max(1, h - top - 2))

    def _scale(self):
        cell, frame = self._cell(0), self.frames[0]
        return self.scale or min(cell.width()/frame.width(), cell.height()/frame.height())

    def _clamp(self):
        cell, frame = self._cell(0), self.frames[0]

        def bound(position, span, size):
            half = min(size/2, span / (2*self._scale()))
            return max(half, min(size - half, position))

        self.center = QPointF(bound(self.center.x(), cell.width(), frame.width()),
                              bound(self.center.y(), cell.height(), frame.height()))
        self.update()

    def zoom(self, factor=None, anchor=None):
        if not self.frames:
            return
        old = self._scale()
        self.scale = 1. if factor is None else min(16., max(.01, old * factor))
        if anchor is not None:
            for i in range(4):
                cell = self._cell(i)
                if cell.contains(anchor):
                    self.center += (anchor - cell.center()) * (1/old - 1/self.scale)
                    break
        self._clamp()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self.zoom(1.25 ** max(-5, min(5, delta/120)), _position(event))
            event.accept()

    def mousePressEvent(self, event):
        if event.button() == _LEFT and self.frames:
            self.drag = _position(event)

    def mouseMoveEvent(self, event):
        if self.drag is not None and event.buttons() & _LEFT:
            position = _position(event)
            self.center -= (position - self.drag) / self._scale()
            self.drag = position
            self._clamp()

    def mouseReleaseEvent(self, event):
        self.drag = None

    def keyPressEvent(self, event):
        keys = {_KEY.Key_Left: (-1, 0), _KEY.Key_Right: (1, 0), _KEY.Key_Up: (0, -1), _KEY.Key_Down: (0, 1)}
        if event.key() in keys and self.frames:
            self.center += QPointF(*keys[event.key()]) * (48/self._scale())
            self._clamp()
        elif event.key() in (_KEY.Key_Equal, _KEY.Key_Plus, _KEY.Key_Minus):
            self.zoom(.8 if event.key() == _KEY.Key_Minus else 1.25)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        for i, frame in enumerate(self.frames):
            cell, scale = self._cell(i), self._scale()
            painter.drawText(round(cell.left() + 4), round(cell.top() - 6), f"{_LABELS[i]}  ·  {scale:.0%}")
            painter.save()
            painter.setClipRect(cell)
            painter.fillRect(cell, self.palette().base())
            painter.setRenderHint(getattr(QPainter, "RenderHint", QPainter).SmoothPixmapTransform, scale < 1.)
            corner = cell.center() - self.center * scale
            painter.drawImage(QRectF(corner.x(), corner.y(), frame.width()*scale, frame.height()*scale), frame)
            painter.restore()
        painter.end()


class PPComparison(QDialog):
    def __init__(self, section):
        super().__init__(section)
        self.section = section
        self.setWindowTitle("四图对照 · PP 模拟（实验性）")
        screen = section.screen() if hasattr(section, "screen") else None
        if screen:
            area = screen.availableGeometry()
            self.resize(min(1150, area.width() - 40), min(820, area.height() - 60))
        else:
            self.resize(1150, 820)
        self.canvas = ComparisonCanvas(self)
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        for name, action in (("适应窗口", self.canvas.fit), ("100%", self.canvas.zoom),
                             ("−", partial(self.canvas.zoom, .8)), ("+", partial(self.canvas.zoom, 1.25))):
            button = QPushButton(name, self)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, run=action: run())
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(getattr(Qt, "TextFormat", Qt).PlainText)
        layout.addWidget(self.status)
        layout.addWidget(self.canvas, 1)
        self.finished.connect(self._release)

    def _release(self):
        self.section._stop_helpers("pp-compare")
        self.canvas.set_frames(())

    def pending(self):
        if self.isVisible():
            self.section._stop_helpers("pp-compare")
            self.status.setText("正在更新四图对照…")

    def refresh(self):
        s = self.section
        if not self.isVisible():
            return
        self.pending()
        if not s.comparison.available():
            return
        key, result = s._selection(), s.current_result()
        strength = result.brand_strength
        pp = key.layers.active_pp
        pp_text = f"{pp.label} {pp.strength}%" if pp else "PP 已关闭"
        lut = f"{s.brand_labels[key.brand_lut]} {strength}%" if key.brand_lut else "品牌 LUT 已关闭"
        text = f"{s.photo.name}  ·  {pp_text}  ·  {lut}  ·  共用基础校色，不含后续调色。滚轮缩放，拖动平移。"

        def ready(frames):
            if self.isVisible() and s.comparison.available() and s.current_result() is result:
                self.canvas.set_frames(frames)
                self.status.setText(text)

        fn = partial(comparison_frames, Path(result.workspace.name), key, strength, result.image)
        s.background("pp-compare", fn, ready, resources=(result.workspace,))
