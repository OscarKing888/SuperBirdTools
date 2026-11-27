"""字体下拉框的两行候选项，按可见行异步绘制真实字样。"""
from __future__ import annotations

import logging
from collections import OrderedDict
from functools import lru_cache
from itertools import islice
from unicodedata import category

from PIL import Image
from PyQt6.QtCore import QObject, QRect, QRectF, QRunnable, QSize, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QImage, QPainter, QPalette
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from birdstamp.render.font_catalog import open_font_face, split_font_face
from birdstamp.render.typography import load_font


def _sample_text(font, text):
    # 与该字面的缺字图案比较，避免为常见字体展开整张 CJK 字符映射表。
    missing = font.getmask("\U0010ffff", mode="L")
    missing_pixels = bytes(missing)

    def supported(char):
        mask = font.getmask(char, mode="L")
        return mask.getbbox() is not None and (mask.size != missing.size or bytes(mask) != missing_pixels)

    def meaningful(char):
        return char.isalnum() or category(char).startswith("S") or category(char) == "Co"

    chars = [char for char in dict.fromkeys(text) if not char.isspace()]
    primary_chars = [char for char in chars if meaningful(char)]
    if any(supported(char) for char in (primary_chars or chars)):
        return text
    words = ["".join(char for char in word if supported(char)) for word in ("飞鸟", "Aa", "123")]
    if words[0] or words[1]:
        return " ".join(word for word in words if word)
    if supported("🐦"):
        return "🐦"

    # 符号字体和其他文字也用自己的字形。旧位图字体可能没有 Unicode 映射表。
    from fontTools.ttLib import TTFont, TTLibError

    try:
        with TTFont(font.path, fontNumber=font.index, lazy=True) as face:
            cmap = face.getBestCmap()
            if not cmap:
                symbols = face["cmap"].getcmap(3, 0)
                cmap = symbols.cmap if symbols is not None else {}
            chars = (chr(code) for code in cmap)
            sample = "".join(islice((ch for ch in chars if meaningful(ch) and supported(ch)), 5))
            return sample or words[2]
    except (OSError, TTLibError):
        return words[2]


def _render_sample(key, text, size):
    if key == "auto":
        font = load_font(None, size)
    else:
        path, face = split_font_face(key)
        font = open_font_face(path.expanduser(), size, face)
    mask = font.getmask(_sample_text(font, text), mode="L")
    if mask.getbbox() is None:
        return QImage()
    image = Image.frombytes("L", mask.size, bytes(mask))
    if font.size != size:
        # 固定字号字体先在原生字号绘制，再缩放到候选行的字号。
        image = image.resize(tuple(max(1, round(n * size / font.size)) for n in image.size),
                             Image.Resampling.LANCZOS)
    return QImage(image.tobytes(), image.width, image.height, image.width, QImage.Format.Format_Indexed8).copy()


class _SampleResults(QObject):
    ready = pyqtSignal(object, QImage)


class _RenderSample(QRunnable):
    def __init__(self, request, results):
        super().__init__()
        self.request = request
        self.results = results

    def run(self):
        _, key, text, size = self.request
        try:
            image = _render_sample(key, text, size)
        except Exception:
            logging.getLogger(__name__).debug("无法预览字体 %s", key, exc_info=True)
            image = QImage()
        self.results.ready.emit(self.request, image)


@lru_cache(maxsize=16)
def _ink_table(rgb):
    return [(alpha << 24) | (rgb & 0xFFFFFF) for alpha in range(256)]


class FontPreviewDelegate(QStyledItemDelegate):
    updated = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self._text = ""
        self._generation = 0
        self._samples = OrderedDict()
        self._busy = False
        # 任务也持有信号对象，面板先关闭时 Qt 会自动断开委托的接收槽。
        self._results = _SampleResults()
        self._results.ready.connect(self._store_sample)

    def set_text(self, text):
        sample = " ".join(text[:80].split())[:32]
        if sample != self._text:
            self._text = sample
            self.updated.emit()

    def invalidate(self):
        self._generation += 1
        self._samples.clear()

    @pyqtSlot(object, QImage)
    def _store_sample(self, request, image):
        self._busy = False
        if request[0] == self._generation:
            self._samples[request] = image
            if len(self._samples) > 128:
                self._samples.popitem(last=False)
        self.updated.emit()

    def _sample(self, key, size):
        request = (self._generation, key, self._text, size)
        if request in self._samples:
            self._samples.move_to_end(request)
            return self._samples[request]
        # 仅 paint 请求可见行。每次完成后由当前视口决定下一项，快速滚动不会积压旧行。
        if not self._busy:
            self._busy = True
            QThreadPool.globalInstance().start(_RenderSample(request, self._results))
        return None

    def sizeHint(self, option, index):
        line = option.fontMetrics.height()
        return QSize(0, line + self._sample_height(line) + 8)

    @staticmethod
    def _sample_height(line):
        return max(22, round(line * 1.4))

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        name = opt.text
        opt.text = ""
        selected = opt.state & QStyle.StateFlag.State_Selected
        if selected:
            # macOS 样式可能跳过空文本项的选中底色；名称与字样共用整行高亮。
            painter.fillRect(opt.rect, opt.palette.highlight())
        opt.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        ink = opt.palette.color(role)
        bounds = opt.rect.adjusted(7, 3, -7, -3)
        line = opt.fontMetrics.height()
        label = QRect(bounds)
        label.setHeight(line)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(ink)
        painter.drawText(label, align, opt.fontMetrics.elidedText(name, Qt.TextElideMode.ElideRight, label.width()))
        sample = bounds.adjusted(0, line + 2, 0, 0)
        dpr = painter.device().devicePixelRatioF()
        image = self._sample(index.data(Qt.ItemDataRole.UserRole), round(self._sample_height(line) * dpr))
        if image is not None:
            if image.isNull():
                painter.drawText(sample, align, "无法预览此字体")
            else:
                if image.colorCount() == 0 or image.color(255) != ink.rgb():
                    image.setColorTable(_ink_table(ink.rgb()))
                scale = min(1 / dpr, sample.height() / image.height())
                height = image.height() * scale
                target = QRectF(sample.x(), sample.y() + (sample.height() - height) / 2,
                                image.width() * scale, height)
                painter.setClipRect(sample, Qt.ClipOperation.IntersectClip)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(target, image)
        painter.restore()
