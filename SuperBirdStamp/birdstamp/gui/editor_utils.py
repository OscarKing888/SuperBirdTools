# Editor UI utilities: color, font, screen picker, placeholder, metadata context.
from __future__ import annotations

import math
import re
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageColor, ImageDraw, ImageOps
from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QAbstractSpinBox, QComboBox, QFormLayout, QLabel, QSizePolicy, QWidget

from birdstamp.config import resolve_bundled_path
from birdstamp.gui.editor_workspace_style import OPTION_LABEL_ALIGNMENT
from birdstamp.gui.template_context import (
    PhotoInfo,
    build_template_context,
    get_template_context_field_options as _provider_field_options,
)

ALIGN_OPTIONS_VERTICAL = ("top", "center", "bottom")
ALIGN_OPTIONS_HORIZONTAL = ("left", "center", "right")

DEFAULT_TEMPLATE_BANNER_COLOR = "#111111"
TEMPLATE_BANNER_COLOR_NONE = "none"
TEMPLATE_BANNER_COLOR_CUSTOM = "custom"
TEMPLATE_BANNER_TOP_PADDING_PX = 16
DEFAULT_TEMPLATE_FONT_TYPE = "auto"
DEFAULT_CROP_EFFECT_ALPHA = 160
PREVIEW_GRID_MODE_ITEMS = (
    ("none", "构图线：不显示"),
    ("thirds", "构图线：均分九宫格"),
    ("golden_thirds", "构图线：黄金分割九宫格"),
    ("square", "构图线：方格网格"),
    ("diag_square", "构图线：对角线 + 方格"),
    ("crosshair", "构图线：中心十字线"),
)
PREVIEW_GRID_MODE_COMBO_WIDTH = 180
PREVIEW_GRID_LINE_WIDTH_COMBO_WIDTH = 96


def safe_color(value: str, fallback: str) -> str:
    text = (value or "").strip()
    if not text:
        return fallback
    try:
        ImageColor.getrgb(text)
    except ValueError:
        return fallback
    return text


def build_color_preview_swatch() -> QLabel:
    swatch = QLabel()
    swatch.setFixedSize(24, 20)
    swatch.setAlignment(Qt.AlignmentFlag.AlignCenter)
    swatch.setStyleSheet("border: 1px solid #2A2A2A; border-radius: 2px;")
    swatch.setToolTip("")
    return swatch


def configure_form_layout(form: QFormLayout) -> None:
    """Normalize QFormLayout growth so fields behave consistently on macOS and Windows."""
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setLabelAlignment(OPTION_LABEL_ALIGNMENT)
    if form.horizontalSpacing() < 12:
        form.setHorizontalSpacing(12)
    if form.verticalSpacing() < 8:
        form.setVerticalSpacing(8)


def set_widget_minimum_width_from_text(
    widget: QWidget,
    text: str,
    *,
    extra_padding: int = 24,
    floor: int = 0,
) -> int:
    """Set a width floor from content text while preserving the native size hint."""
    width = max(int(floor), int(widget.sizeHint().width()))
    sample = str(text or "").strip()
    if sample:
        width = max(width, int(widget.fontMetrics().horizontalAdvance(sample) + extra_padding))
    widget.setMinimumWidth(width)
    return width


def configure_spinbox_minimum_width(
    spin: QAbstractSpinBox,
    *,
    sample_text: str,
    extra_padding: int = 40,
    expanding: bool = False,
) -> int:
    """Give spin boxes enough horizontal room for text plus native step buttons."""
    width = set_widget_minimum_width_from_text(
        spin,
        sample_text,
        extra_padding=extra_padding,
    )
    if expanding:
        policy = spin.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.MinimumExpanding)
        spin.setSizePolicy(policy)
    return width


def set_color_preview_swatch(
    swatch: QLabel | None,
    value: str | None,
    *,
    fallback: str = "#FFFFFF",
    allow_none: bool = False,
) -> None:
    if swatch is None:
        return
    raw = str(value or "").strip()
    lowered = raw.lower()
    if allow_none and lowered in {"", "none", "transparent", "off", "false", "0"}:
        swatch.setText("无")
        swatch.setToolTip("透明")
        swatch.setStyleSheet(
            "background: #E3E5E8; color: #4A4A4A; border: 1px dashed #7A7A7A; border-radius: 2px; font-size: 10px;"
        )
        return
    color_text = safe_color(raw, fallback).upper()
    swatch.setText("")
    swatch.setToolTip(color_text)
    swatch.setStyleSheet(f"background: {color_text}; border: 1px solid #2A2A2A; border-radius: 2px;")


def normalize_template_banner_color(value: Any, default: str = DEFAULT_TEMPLATE_BANNER_COLOR) -> str:
    fallback = safe_color(default, DEFAULT_TEMPLATE_BANNER_COLOR)
    if value is None:
        return fallback
    text = str(value).strip()
    if not text:
        return fallback
    lowered = text.lower()
    if lowered in {"none", "transparent", "off", "false", "0"}:
        return TEMPLATE_BANNER_COLOR_NONE
    return safe_color(text, fallback)


def template_banner_fill_color(value: Any) -> str | None:
    color = normalize_template_banner_color(value)
    if color == TEMPLATE_BANNER_COLOR_NONE:
        return None
    return color


def normalize_template_font_type(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return DEFAULT_TEMPLATE_FONT_TYPE
    lowered = text.lower()
    if lowered in {"auto", "default", "system", "none"}:
        return DEFAULT_TEMPLATE_FONT_TYPE
    return text


def path_key(path: Path) -> str:
    return str(path.resolve(strict=False)).casefold()


def sanitize_template_name(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    safe = re.sub(r"[\\/:*?\"<>|]+", "_", text)
    safe = safe.replace(" ", "_").strip("._")
    return safe


def crop_ratio_index(combo: QComboBox, value: Any, *, add_missing: bool = False) -> int:
    """模板与逐图设置共用比例匹配。恢复预设外的比例时保留实际数值。"""
    from birdstamp.gui.editor_core import RATIO_FREE, RATIO_NO_CROP, parse_ratio_value

    ratio = parse_ratio_value(value)
    for index in range(combo.count()):
        option = combo.itemData(index)
        if option == ratio:
            return index
        if isinstance(ratio, float) and isinstance(option, (int, float)) and math.isclose(option, ratio):
            return index
    if not add_missing:
        return -1
    if isinstance(ratio, float):
        fraction = Fraction(ratio).limit_denominator(100)
        label = (f"{fraction.numerator}:{fraction.denominator}"
                 if math.isclose(float(fraction), ratio) else f"{ratio:.8g}:1")
    else:
        label = {None: "原比例", RATIO_NO_CROP: "不裁切", RATIO_FREE: "自由"}[ratio]
    combo.addItem(label, ratio)
    return combo.count() - 1


def build_metadata_context(path: Path | PhotoInfo, raw_metadata: dict[str, Any]) -> dict[str, str]:
    """构建用于模板和 UI 的元数据上下文字典。

    当前实现委托给 PhotoInfo + template_context 数据源装配，便于后续继续扩展字段来源。
    """
    return build_template_context(path, raw_metadata)


def get_template_context_field_options() -> list[tuple[str, str, str]]:
    """返回统一「数据源/字段」选项列表，供模板编辑下拉使用。

    字段定义下沉到各 TemplateContextProvider 类中，这里只做薄封装。
    """
    return _provider_field_options()


def pil_to_qpixmap(image: Image.Image, *, max_pixels: int | None = None) -> QPixmap:
    """Convert a PIL Image to a QPixmap (RGBA round-trip).

    When ``max_pixels`` is set, downscale oversized images before Qt conversion.
    """
    if max_pixels is not None and max_pixels > 0:
        current_pixels = image.width * image.height
        if current_pixels > max_pixels:
            scale = (max_pixels / float(current_pixels)) ** 0.5
            target_w = max(1, int(image.width * scale))
            target_h = max(1, int(image.height * scale))
            image = image.resize((target_w, target_h), Image.Resampling.LANCZOS)
    if image.mode == "RGB":
        # 不透明图直接走 RGB888：省去 RGBA 转换副本和 QImage 深拷贝。fromImage 在返回前
        # 已把像素复制进 QPixmap，因此 data 只需在本调用期间存活。
        data = image.tobytes("raw", "RGB")
        q_image = QImage(data, image.width, image.height, image.width * 3, QImage.Format.Format_RGB888)
        pixmap = QPixmap.fromImage(q_image)
        del q_image, data
        return pixmap
    rgba = image.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    q_image = QImage(data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(q_image.copy())


def _default_placeholder_path() -> Path:
    """Locate bundled images/default.jpg in dev/frozen layouts."""
    return resolve_bundled_path("images", "default.jpg")


def build_placeholder_image(width: int = 1600, height: int = 1000) -> Image.Image:
    width = max(320, width)
    height = max(220, height)
    src = _default_placeholder_path()
    if src.exists():
        try:
            return ImageOps.fit(
                Image.open(src).convert("RGB"),
                (width, height),
                method=Image.Resampling.LANCZOS,
            )
        except Exception:
            pass
    # Fallback: simple dark gradient when image is unavailable
    image = Image.new("RGB", (width, height), color="#2C3340")
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / float(max(1, height - 1))
        r = int(40 + (58 - 40) * ratio)
        g = int(49 + (70 - 49) * ratio)
        b = int(62 + (86 - 62) * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b), width=1)
    return image


# -------- Screen color picker (Qt) --------
_ACTIVE_SCREEN_COLOR_PICKERS: list["_ScreenColorPickerSession"] = []


def _sample_screen_color_at(global_pos: QPoint) -> str | None:
    screen = QGuiApplication.screenAt(global_pos)
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is None:
        return None
    geo = screen.geometry()
    local_x = global_pos.x() - geo.x()
    local_y = global_pos.y() - geo.y()
    if local_x < 0 or local_y < 0:
        return None
    sample = screen.grabWindow(0, local_x, local_y, 1, 1)
    if sample.isNull():
        return None
    image = sample.toImage()
    if image.isNull():
        return None
    color = QColor.fromRgb(image.pixel(0, 0))
    return color.name(QColor.NameFormat.HexRgb).upper()


class _ScreenColorPickerOverlay(QWidget):
    colorPicked = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, geometry: QRect, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(geometry)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        _ = event
        self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            color = _sample_screen_color_at(event.globalPosition().toPoint())
            if color:
                self.colorPicked.emit(color)
            else:
                self.cancelled.emit()
            return
        if event.button() in {Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton}:
            self.cancelled.emit()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        _ = event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 26))
        pos = self.mapFromGlobal(QCursor.pos())
        sample = _sample_screen_color_at(QCursor.pos())
        sample_color = QColor(sample) if sample else QColor("#FFFFFF")
        preview_size = 32
        preview_rect = QRectF(
            float(pos.x() + 16),
            float(pos.y() + 16),
            float(preview_size),
            float(preview_size),
        )
        if preview_rect.right() > self.width() - 8:
            preview_rect.moveLeft(float(max(8, pos.x() - preview_size - 16)))
        if preview_rect.bottom() > self.height() - 8:
            preview_rect.moveTop(float(max(8, pos.y() - preview_size - 16)))
        painter.setPen(QPen(QColor("#111111"), 1))
        painter.setBrush(sample_color)
        painter.drawRect(preview_rect)
        text = f"{sample or '-'}  左键取色 / 右键或Esc取消"
        text_rect = QRectF(
            preview_rect.left(),
            preview_rect.bottom() + 6.0,
            280.0,
            22.0,
        )
        if text_rect.right() > self.width() - 8:
            text_rect.moveLeft(float(max(8, self.width() - text_rect.width() - 8)))
        if text_rect.bottom() > self.height() - 8:
            text_rect.moveTop(float(max(8, preview_rect.top() - text_rect.height() - 6.0)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 20, 20, 180))
        painter.drawRoundedRect(text_rect, 4.0, 4.0)
        painter.setPen(QPen(QColor("#F6F6F6"), 1))
        painter.drawText(text_rect.adjusted(8.0, 0.0, -8.0, 0.0), int(Qt.AlignmentFlag.AlignVCenter), text)
        painter.end()


class _ScreenColorPickerSession:
    def __init__(self, *, parent: QWidget | None, on_picked: Callable[[str], None]) -> None:
        self._parent = parent
        self._on_picked = on_picked
        self._overlays: list[_ScreenColorPickerOverlay] = []
        self._finished = False

    def start(self) -> None:
        screens = QGuiApplication.screens()
        if not screens:
            return
        for screen in screens:
            overlay = _ScreenColorPickerOverlay(screen.geometry(), parent=None)
            overlay.colorPicked.connect(self._handle_color_picked)
            overlay.cancelled.connect(self._handle_cancelled)
            self._overlays.append(overlay)
        _ACTIVE_SCREEN_COLOR_PICKERS.append(self)
        for overlay in self._overlays:
            overlay.show()
            overlay.raise_()
        if self._overlays:
            self._overlays[0].activateWindow()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        for overlay in self._overlays:
            overlay.hide()
            overlay.deleteLater()
        self._overlays.clear()
        if self in _ACTIVE_SCREEN_COLOR_PICKERS:
            _ACTIVE_SCREEN_COLOR_PICKERS.remove(self)

    def _handle_color_picked(self, color: str) -> None:
        self._finish()
        try:
            self._on_picked(color)
        except Exception:
            return

    def _handle_cancelled(self) -> None:
        self._finish()


def start_screen_color_picker(*, parent: QWidget | None, on_picked: Callable[[str], None]) -> None:
    session = _ScreenColorPickerSession(parent=parent, on_picked=on_picked)
    session.start()
