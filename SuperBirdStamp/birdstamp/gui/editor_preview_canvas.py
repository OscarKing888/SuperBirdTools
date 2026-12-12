# -*- coding: utf-8 -*-
"""editor_preview_canvas.py – BirdStamp editor's PreviewCanvas subclass.

Extends ``app_common.preview_canvas.PreviewCanvas`` with two editor-specific
overlays:

* **Bird detection box** – semi-transparent blue fill + border.
* **Crop-effect shade** – darkened path outside the intended crop rectangle.

When crop-edit mode is on, draws a 9-grid (8 handles: corners + edge midpoints)
and allows dragging to adjust the crop box; aspect ratio can be locked by
template ratio or free.
"""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QWidget

from app_common.preview_canvas import FocusCenteredPreviewCanvas, PreviewOverlayOptions, PreviewOverlayState
from app_common.perf_probe import elapsed_ms, perf_counter
from birdstamp.gui.edit_modes import (
    EDIT_MODE_CROP_ADJUST,
    EDIT_MODE_NONE,
    EDIT_MODE_REFERENCE_REGION,
    CropAdjustEditMode,
    EditModeController,
    ReferenceRegionEditMode,
)
from birdstamp.gui.editor_utils import DEFAULT_CROP_EFFECT_ALPHA as _DEFAULT_CROP_EFFECT_ALPHA
from birdstamp.perf import DragProbe
from .crop_resolution_overlay import CropResolutionOverlayMixin
from .video_safe_frame import inscribed_safe_frame

NormalizedBox = tuple[float, float, float, float]

# Handle names for 9-grid: 4 corners + 4 edges
_CROP_HANDLES = ("nw", "n", "ne", "e", "se", "s", "sw", "w")
_HANDLE_HIT_RADIUS = 8
_MIN_CROP_SIZE = 0.02
_MIN_VISIBLE_OVERLAP = _MIN_CROP_SIZE


@dataclass(slots=True)
class EditorPreviewOverlayState(PreviewOverlayState):
    """Editor-specific overlay payloads.

    Extends the base preview overlay state (focus box) with editor overlays.
    """

    bird_box: "NormalizedBox | None" = None
    crop_effect_box: "NormalizedBox | None" = None
    reference_regions: tuple["NormalizedBox", ...] = ()
    reference_diagnostics: tuple = ()
    subject_points: tuple = ()
    alignment_crop_box: "NormalizedBox | None" = None
    focus_polygon: tuple = ()
    bird_polygon: tuple = ()
    crop_polygon: tuple = ()
    intersection_box: "NormalizedBox | None" = None
    union_box: "NormalizedBox | None" = None
    platform_safe_area_box: "NormalizedBox | None" = None
    platform_safe_area: str = 'off'
    # 一键推荐进行中的草稿：((框, 文字, 是否已失配), …)；只供观看，不可编辑、不写入选区。
    region_drafts: tuple = ()


@dataclass(slots=True)
class EditorPreviewOverlayOptions(PreviewOverlayOptions):
    """Editor-specific preview overlay options."""

    show_bird_box: bool = False
    show_crop_effect: bool = False
    crop_effect_alpha: int = _DEFAULT_CROP_EFFECT_ALPHA
    show_reference_regions: bool = False


class EditorPreviewCanvas(CropResolutionOverlayMixin, FocusCenteredPreviewCanvas):
    """PreviewCanvas specialised for the BirdStamp photo editor.

    Adds bird-detection-box and crop-effect-shade overlays on top of the
    base class capabilities.  When crop-edit mode is on, draws 9-grid handles
    and allows drag-to-adjust with optional ratio lock.
    """

    overlay_exit_requested = pyqtSignal()
    crop_box_changed = pyqtSignal(tuple)  # (l, t, r, b) normalized
    reference_region_changed = pyqtSignal(tuple)  # tuple of (l, t, r, b) normalized boxes
    reference_match_edited = pyqtSignal(int, object)  # 原编号、源图框；None 撤销该编号的手动修正。
    crop_drag_started = pyqtSignal()
    crop_drag_finished = pyqtSignal()
    viewport_interacted = pyqtSignal()
    viewport_content_changed = pyqtSignal()
    scale_edited = pyqtSignal()

    def __init__(
        self,
        parent: "QWidget | None" = None,
        *,
        placeholder_text: str = "暂无预览",
    ) -> None:
        super().__init__(parent, placeholder_text=placeholder_text)
        self._bird_box: "NormalizedBox | None" = None
        self._show_bird_box: bool = False
        self._crop_effect_box: "NormalizedBox | None" = None
        self._show_crop_effect: bool = False
        self._crop_effect_alpha: int = _DEFAULT_CROP_EFFECT_ALPHA
        self._crop_edit_mode: bool = False
        self._crop_ratio: float | None = None  # None = use image aspect when constraining
        self._ratio_free: bool = False
        self._dragging_handle: str | None = None
        self._drag_start_box: "NormalizedBox | None" = None
        self._drag_start_pos: "QPointF | None" = None
        self._has_pan: bool = False
        self._video_safe_frame_size: tuple[int, int] | None = None
        self._platform_safe_area_box = None
        self._platform_safe_area = 'off'
        self._region_drafts: tuple = ()
        self._reference_regions: tuple["NormalizedBox", ...] = ()
        self._reference_diagnostics: tuple = ()
        self._subject_points: tuple = ()
        self._alignment_crop_box = None
        self._intersection_box = None
        self._union_box = None
        self._focus_polygon = self._bird_polygon = self._crop_polygon = ()
        self._show_reference_regions: bool = False
        self._reference_region_labels: tuple[str, ...] = ()
        self.reference_region_creation_enabled = True
        self._edit_modes = EditModeController(self)
        self._edit_modes.register(ReferenceRegionEditMode())
        self._edit_modes.register(CropAdjustEditMode())
        self._drag_probe = DragProbe()
        self.setMouseTracking(True)
        self._init_crop_resolution()

    def fit_to_window(self) -> None:
        """显式适应窗口只重置视野；启用焦点锁定时也可重置缩放，不重新渲染。"""
        if self._source_pixmap is None:
            return
        content = self.contentsRect()
        scale = min(content.width() / max(1, self._source_pixmap.width()),
                    content.height() / max(1, self._source_pixmap.height()))
        self.set_display_scale_percent(scale * 100, preserve_view=False)

    def viewport_state(self):
        center = self._view_center_ratio()
        return (self._zoom, center) if center is not None else None

    def apply_viewport_state(self, state, *, from_interaction=False):
        if state is None or self._source_pixmap is None:
            return
        zoom, center = state
        previous = self._zoom
        self._zoom = max(self._min_zoom, min(self._max_zoom, zoom))
        self._apply_view_center_ratio(center)
        self._clamp_offset()
        self._update_cursor()
        self.update()
        self._emit_display_scale_percent_changed()
        if from_interaction and self._zoom != previous:
            self.scale_edited.emit()

    def set_source_pixmap(self, pixmap, **kwargs):
        session = getattr(self, "overlay_session", None)
        if session and session.drag and not session._drawing:
            session.cancel()
        self._finish_crop_resolution_drag(commit=False)
        super().set_source_pixmap(pixmap, **kwargs)
        self.viewport_content_changed.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.viewport_content_changed.emit()

    def set_display_scale_percent(self, value, *, preserve_view=True):
        previous = self._zoom
        changed = super().set_display_scale_percent(value, preserve_view=preserve_view)
        if changed:
            if self._zoom != previous:
                self.scale_edited.emit()
            self.viewport_interacted.emit()
        return changed

    def wheelEvent(self, event):
        previous = self._zoom
        super().wheelEvent(event)
        if event.isAccepted():
            if self._zoom != previous:
                self.scale_edited.emit()
            self.viewport_interacted.emit()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        start = perf_counter()
        super().paintEvent(event)
        self._paint_crop_resolution_ui()
        self._paint_video_safe_frame_ui()
        self._paint_platform_safe_area_ui()
        self._drag_probe.add_paint(elapsed_ms(start))

    def set_video_safe_frame_size(self, size: tuple[int, int] | None) -> None:
        if size == self._video_safe_frame_size:
            return
        self._video_safe_frame_size = size
        self.update()

    def _paint_platform_safe_area_ui(self) -> None:
        """平台参考框只绘制到窗口，不进入图片、GIF、视频或叠加导出。"""
        box = self._platform_safe_area_box
        draw = self._display_rect()
        if box is None or draw is None:
            return
        rect = QRectF(draw.left()+box[0]*draw.width(), draw.top()+box[1]*draw.height(),
                      (box[2]-box[0])*draw.width(), (box[3]-box[1])*draw.height())
        from birdstamp.overlays.safe_area_options import current_options
        label = current_options()['labels'].get(self._platform_safe_area, '')
        painter = QPainter(self)
        try:
            painter.setClipRect(self.contentsRect())
            color = QColor('#6EDCB8')
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
            self._draw_crop_resolution_label(painter, rect, f'{label} · 叠加安全框', color, bottom=True)
        finally:
            painter.end()

    def _video_safe_frame_rect(self, draw_rect: QRectF) -> QRectF | None:
        if self._video_safe_frame_size is None:
            return None
        box = self._crop_effect_box
        bounds = (
            QRectF(draw_rect.left() + box[0] * draw_rect.width(),
                   draw_rect.top() + box[1] * draw_rect.height(),
                   (box[2] - box[0]) * draw_rect.width(),
                   (box[3] - box[1]) * draw_rect.height())
            if box is not None else draw_rect
        )
        coordinates = inscribed_safe_frame(
            (bounds.x(), bounds.y(), bounds.width(), bounds.height()),
            self._video_safe_frame_size,
        )
        return QRectF(*coordinates) if coordinates is not None else None

    def _paint_video_safe_frame_ui(self) -> None:
        if self._video_safe_frame_size is None:
            return
        draw_rect = self._display_rect()
        if draw_rect is None:
            return
        rect = self._video_safe_frame_rect(draw_rect)
        if rect is None or not rect.intersects(QRectF(self.contentsRect())):
            return
        painter = QPainter(self)
        try:
            painter.setClipRect(self.contentsRect())
            color = QColor("#FFBE55")
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
            width, height = self._video_safe_frame_size
            self._draw_crop_resolution_label(
                painter, rect, f"视频安全框 · {width} × {height}", color, bottom=True,
            )
        finally:
            painter.end()

    # ------------------------------------------------------------------
    # Public API – crop edit (9-grid)
    # ------------------------------------------------------------------

    def set_crop_edit_mode(self, enabled: bool) -> None:
        if self._crop_edit_mode == enabled:
            return
        self._finish_crop_resolution_drag(commit=False)
        self._crop_edit_mode = enabled
        if enabled:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        if enabled and self._crop_effect_box is None:
            self._crop_effect_box = (0.0, 0.0, 1.0, 1.0)
        self._dragging_handle = None
        self._drag_start_box = None
        self._drag_start_pos = None
        self._has_pan = False
        self.update()

    def set_crop_ratio_constraint(self, ratio: float | None, free: bool) -> None:
        self._crop_ratio = ratio
        self._ratio_free = free
        self.update()

    def crop_edit_mode(self) -> bool:
        return self._crop_edit_mode

    def has_pan(self) -> bool:
        """Return whether current crop box has been panned (dragged by center handle)."""
        return bool(self._has_pan)

    # ------------------------------------------------------------------
    # Public API – 编辑模式 FSM 与去抖动参考区
    # ------------------------------------------------------------------

    def set_edit_mode(self, mode_id: str | None) -> None:
        """切换预览交互编辑模式（如去抖动参考区框选）。"""
        if self._edit_modes.set_active(mode_id):
            self.update()

    def edit_mode(self) -> str:
        return self._edit_modes.active_id()

    def display_rect(self) -> "QRectF | None":
        """当前 pixmap 在 widget 上的绘制矩形（供编辑模式做坐标换算）。"""
        return self._display_rect()

    def widget_to_norm(self, draw_rect: "QRectF", x: float, y: float) -> tuple[float, float]:
        return self._widget_to_norm(draw_rect, x, y)

    def set_reference_regions(self, regions) -> None:
        if self._set_reference_regions_no_update(regions):
            self.update()

    def set_reference_edit_source(self, source) -> None:
        """快预览切图可能复用同样的框；路径变化仍必须取消上一张的鼠标手势。"""
        if source != getattr(self, '_reference_edit_source', None):
            mode = self._edit_modes.active_mode()
            if isinstance(mode, ReferenceRegionEditMode):
                mode.cancel(self)
            self._reference_edit_source = source

    def reference_regions(self) -> tuple["NormalizedBox", ...]:
        return self._reference_regions

    def displayed_reference_regions(self) -> tuple["NormalizedBox", ...]:
        mode = self._edit_modes.active_mode()
        if isinstance(mode, ReferenceRegionEditMode):
            return mode.preview_regions(self._reference_regions)
        return self._reference_regions

    def replace_reference_region(self, index: int, box: "NormalizedBox") -> None:
        """只替换命中的区域；松手后一次提交，保留其它区域。"""
        if not 0 <= index < len(self._reference_regions):
            return
        if not self.reference_region_creation_enabled:
            if self._reference_regions[index] != box:
                self.reference_match_edited.emit(index, box)
            return
        regions = list(self._reference_regions)
        regions[index] = box
        if self._set_reference_regions_no_update(regions):
            self.reference_region_changed.emit(self._reference_regions)
            self.update()

    def delete_reference_region(self, index: int) -> None:
        if not 0 <= index < len(self._reference_regions):
            return
        if not self.reference_region_creation_enabled:
            self.reference_match_edited.emit(index, None)
            return
        regions = tuple(box for i, box in enumerate(self._reference_regions) if i != index)
        if self._set_reference_regions_no_update(regions):
            self.reference_region_changed.emit(self._reference_regions)
            self.update()

    def set_reference_region_labels(self, labels: tuple[str, ...]) -> None:
        if self._reference_region_labels != labels:
            self._reference_region_labels = labels
            self.update()

    def set_show_reference_regions(self, enabled: bool) -> None:
        if self._set_show_reference_regions_no_update(enabled):
            self.update()

    def commit_reference_region(self, box: "NormalizedBox | None", *, append: bool = False) -> None:
        """由编辑模式回调：追加/替换/清除参考区，并发出变更信号。"""
        if box is None:
            regions: tuple[NormalizedBox, ...] = ()
        elif append:
            regions = self._reference_regions + (tuple(float(v) for v in box),)
        else:
            regions = (tuple(float(v) for v in box),)
        self._set_reference_regions_no_update(regions)
        self.reference_region_changed.emit(self._reference_regions)
        self.update()

    # ------------------------------------------------------------------
    # Public API – bird box
    # ------------------------------------------------------------------

    def set_bird_box(self, bird_box: "NormalizedBox | None") -> None:
        if self._set_bird_box_no_update(bird_box):
            self.update()

    def set_show_bird_box(self, enabled: bool) -> None:
        if self._set_show_bird_box_no_update(enabled):
            self.update()

    # ------------------------------------------------------------------
    # Public API – crop-effect shade
    # ------------------------------------------------------------------

    def set_crop_effect_box(self, crop_effect_box: "NormalizedBox | None") -> None:
        if self._set_crop_effect_box_no_update(crop_effect_box):
            self.update()

    def set_show_crop_effect(self, enabled: bool) -> None:
        if self._set_show_crop_effect_no_update(enabled):
            self.update()

    def set_crop_effect_alpha(self, alpha: int) -> None:
        if self._set_crop_effect_alpha_no_update(alpha):
            self.update()

    # ------------------------------------------------------------------
    # Extension hooks
    # ------------------------------------------------------------------

    def _apply_overlay_state_data(self, state: "PreviewOverlayState") -> bool:
        changed = super()._apply_overlay_state_data(state)
        if not isinstance(state, EditorPreviewOverlayState):
            return changed
        for name in ('platform_safe_area_box', 'platform_safe_area', 'region_drafts'):
            value = getattr(state, name)
            if getattr(self, '_'+name) != value:
                setattr(self, '_'+name, value)
                changed = True
        if self._set_bird_box_no_update(state.bird_box):
            changed = True
        if self._set_crop_effect_box_no_update(state.crop_effect_box):
            changed = True
        if self._set_reference_regions_no_update(state.reference_regions):
            changed = True
        if self._reference_diagnostics != state.reference_diagnostics:
            self._reference_diagnostics = state.reference_diagnostics
            changed = True
        if self._subject_points != state.subject_points:
            self._subject_points = state.subject_points
            changed = True
        if self._alignment_crop_box != state.alignment_crop_box:
            self._alignment_crop_box = state.alignment_crop_box
            changed = True
        for name in ('focus_polygon','bird_polygon','crop_polygon'):
            value = getattr(state,name)
            if getattr(self,'_'+name) != value:
                setattr(self,'_'+name,value)
                changed = True
        if self._intersection_box != state.intersection_box:
            self._intersection_box = state.intersection_box
            changed = True
        if self._union_box != state.union_box:
            self._union_box = state.union_box
            changed = True
        return changed

    def _apply_overlay_options_data(self, options: "PreviewOverlayOptions") -> bool:
        changed = super()._apply_overlay_options_data(options)
        if not isinstance(options, EditorPreviewOverlayOptions):
            return changed
        if self._set_show_bird_box_no_update(options.show_bird_box):
            changed = True
        if self._set_show_crop_effect_no_update(options.show_crop_effect):
            changed = True
        if self._set_crop_effect_alpha_no_update(options.crop_effect_alpha):
            changed = True
        if self._set_show_reference_regions_no_update(options.show_reference_regions):
            changed = True
        return changed

    def _on_source_cleared(self) -> None:
        self.set_crop_pixel_context(None)
        self._reference_edit_source = None
        mode = self._edit_modes.active_mode()
        if isinstance(mode, ReferenceRegionEditMode):
            mode.cancel(self)
        self._reference_regions = ()
        self._reference_diagnostics = ()
        self._region_drafts = ()
        self._subject_points = ()
        self._alignment_crop_box = None
        self._intersection_box = None
        self._union_box = None
        self._focus_polygon = self._bird_polygon = self._crop_polygon = ()
        self._bird_box = None
        self._crop_effect_box = None
        self._dragging_handle = None
        self._drag_start_box = None
        self._drag_start_pos = None
        self._has_pan = False

    def _paint_overlays(self, painter, draw_rect, content_rect) -> None:  # type: ignore[override]
        if self._show_bird_box and self._bird_polygon:
            self._paint_polygon(painter,draw_rect,content_rect,self._bird_polygon,'#4299E1')
        if self._show_bird_box and self._bird_box:
            self._paint_bird_overlay(painter, draw_rect, content_rect)
        if self._show_crop_effect and self._crop_effect_box:
            self._paint_crop_shade(painter, draw_rect, content_rect)
        if self._crop_edit_mode and self._crop_effect_box:
            self._paint_crop_handles(painter, draw_rect, content_rect)
        if self._subject_points:
            self._paint_subject_points(painter, draw_rect, content_rect)
        if self._show_reference_regions:
            if self._reference_diagnostics:
                self._paint_tracking_diagnostics(painter, draw_rect, content_rect)
            elif self._reference_regions:
                self._paint_reference_regions(painter, draw_rect, content_rect)
        if self._region_drafts:
            self._paint_region_drafts(painter, draw_rect, content_rect)
        if self._show_crop_effect and self._alignment_crop_box:
            self._paint_alignment_crop(painter, draw_rect, content_rect)
        if self._show_crop_effect and self._crop_polygon:
            self._paint_polygon(painter,draw_rect,content_rect,self._crop_polygon,'#45D6E8',dashed=True,label='成片保留范围')
        if self._union_box is not None:
            left, top, right, bottom = self._union_box
            self._paint_polygon(painter, draw_rect, content_rect,
                                ((left, top), (right, top), (right, bottom), (left, bottom)),
                                '#F5A623', label='整组完整范围（并集）')
        if self._intersection_box is not None:
            left, top, right, bottom = self._intersection_box
            self._paint_polygon(painter, draw_rect, content_rect,
                                ((left, top), (right, top), (right, bottom), (left, bottom)),
                                '#45D6E8', dashed=True, label='共同无黑边范围（交集）', label_at_bottom=True)
        self._edit_modes.paint(painter, draw_rect, content_rect)

    @staticmethod
    def _widget_polygon(draw_rect, points):
        return QPolygonF([QPointF(draw_rect.left()+x*draw_rect.width(),draw_rect.top()+y*draw_rect.height()) for x,y in points])

    def _paint_polygon(self,painter,draw_rect,content_rect,points,color,*,dashed=False,label='',label_at_bottom=False):
        polygon = self._widget_polygon(draw_rect,points)
        painter.save()
        painter.setClipRect(draw_rect.intersected(QRectF(content_rect)))
        painter.setPen(QPen(QColor(color),2,Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(polygon)
        if label:
            bounds = polygon.boundingRect()
            p = bounds.bottomLeft()+QPointF(5,-5) if label_at_bottom else bounds.topLeft()+QPointF(5,painter.fontMetrics().ascent()+3)
            painter.drawText(p,label)
        painter.restore()

    def _paint_region_drafts(self, painter, draw_rect, content_rect):
        """推荐草稿一律虚线：蓝色为预检中，红色为已在某张抽样失配；与黄色实线的已确定选区区分。

        标签带半透明底，在杂乱纹理上也能读出编号。
        """
        painter.save()
        painter.setClipRect(draw_rect.intersected(QRectF(content_rect)))
        metrics = painter.fontMetrics()
        for (left, top, right, bottom), label, failed in self._region_drafts:
            color = QColor('#FF5252' if failed else '#4DA3FF')
            rect = QRectF(draw_rect.left()+left*draw_rect.width(), draw_rect.top()+top*draw_rect.height(),
                          (right-left)*draw_rect.width(), (bottom-top)*draw_rect.height())
            painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)
            chip = QRectF(rect.left()+3, rect.top()+3, metrics.horizontalAdvance(label)+8, metrics.height()+2)
            painter.fillRect(chip, QColor(0, 0, 0, 150))
            painter.setPen(color.lighter(130))
            painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def _paint_focus_box(self,painter,draw_rect,content):
        if self._focus_polygon:
            self._paint_polygon(painter,draw_rect,content,self._focus_polygon,'#FF5252')
        else:
            super()._paint_focus_box(painter,draw_rect,content)

    def _paint_alignment_crop(self, painter, draw_rect, content_rect):
        l,t,r,b = self._alignment_crop_box
        rect = QRectF(draw_rect.left()+l*draw_rect.width(), draw_rect.top()+t*draw_rect.height(),
                      (r-l)*draw_rect.width(), (b-t)*draw_rect.height())
        painter.save()
        painter.setClipRect(QRectF(content_rect))
        painter.setPen(QPen(QColor('#45D6E8'), 2, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.drawText(QPointF(rect.left()+6, rect.top()+painter.fontMetrics().ascent()+6), '成片保留范围')
        painter.restore()

    def _composition_grid_target_rect(self, draw_rect: QRectF, content_rect) -> QRectF:  # type: ignore[override]
        """构图线优先限制在当前裁切范围内，避免覆盖到裁切外区域。"""
        box = self._crop_effect_box
        if box is None:
            return draw_rect
        crop_rect = QRectF(
            draw_rect.left() + box[0] * draw_rect.width(),
            draw_rect.top() + box[1] * draw_rect.height(),
            max(0.0, (box[2] - box[0]) * draw_rect.width()),
            max(0.0, (box[3] - box[1]) * draw_rect.height()),
        ).intersected(draw_rect)
        if crop_rect.width() < 1.0 or crop_rect.height() < 1.0:
            return draw_rect
        return crop_rect

    # ------------------------------------------------------------------
    # Private overlay painters
    # ------------------------------------------------------------------

    def _set_bird_box_no_update(self, bird_box: "NormalizedBox | None") -> bool:
        if self._bird_box == bird_box:
            return False
        self._bird_box = bird_box
        return True

    def _set_show_bird_box_no_update(self, enabled: bool) -> bool:
        parsed = bool(enabled)
        if self._show_bird_box == parsed:
            return False
        self._show_bird_box = parsed
        return True

    def _set_crop_effect_box_no_update(self, crop_effect_box: "NormalizedBox | None") -> bool:
        if crop_effect_box is None and self._crop_edit_mode:
            crop_effect_box = (0.0, 0.0, 1.0, 1.0)
        if self._crop_effect_box == crop_effect_box:
            return False
        self._crop_effect_box = crop_effect_box
        return True

    def _set_show_crop_effect_no_update(self, enabled: bool) -> bool:
        parsed = bool(enabled)
        if self._show_crop_effect == parsed:
            return False
        self._show_crop_effect = parsed
        return True

    def _set_crop_effect_alpha_no_update(self, alpha: int) -> bool:
        parsed = max(0, min(255, int(alpha)))
        if parsed == self._crop_effect_alpha:
            return False
        self._crop_effect_alpha = parsed
        return True

    @staticmethod
    def _coerce_reference_regions(regions) -> tuple["NormalizedBox", ...]:
        coerced: list[NormalizedBox] = []
        if isinstance(regions, (list, tuple)):
            for item in regions:
                if isinstance(item, (list, tuple)) and len(item) == 4:
                    try:
                        coerced.append(
                            (float(item[0]), float(item[1]), float(item[2]), float(item[3]))
                        )
                    except (TypeError, ValueError):
                        continue
        return tuple(coerced)

    def _set_reference_regions_no_update(self, regions) -> bool:
        coerced = self._coerce_reference_regions(regions)
        if coerced == self._reference_regions:
            return False
        mode = self._edit_modes.active_mode()
        if isinstance(mode, ReferenceRegionEditMode):
            mode.cancel(self)
        self._reference_regions = coerced
        return True

    def _set_show_reference_regions_no_update(self, enabled: bool) -> bool:
        parsed = bool(enabled)
        if self._show_reference_regions == parsed:
            return False
        self._show_reference_regions = parsed
        return True

    def _paint_reference_regions(self, painter, draw_rect: "QRectF", content_rect) -> None:
        visible_rect = draw_rect.intersected(QRectF(content_rect))
        if visible_rect.width() < 1.0 or visible_rect.height() < 1.0:
            return
        fill = QColor("#FFD166")
        fill.setAlpha(48)
        pen = QPen(QColor("#FFB703"))
        pen.setWidth(2)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        for index, box in enumerate(self.displayed_reference_regions()):
            rect = QRectF(
                draw_rect.left() + box[0] * draw_rect.width(),
                draw_rect.top() + box[1] * draw_rect.height(),
                max(0.0, (box[2] - box[0]) * draw_rect.width()),
                max(0.0, (box[3] - box[1]) * draw_rect.height()),
            ).intersected(visible_rect)
            if rect.width() < 1.0 or rect.height() < 1.0:
                continue
            painter.fillRect(rect, fill)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(pen)
            painter.drawRect(rect)
            label = self._reference_region_labels[index] if index < len(self._reference_region_labels) else str(index + 1)
            painter.drawText(QPointF(rect.left() + 7, rect.top() + painter.fontMetrics().ascent() + 5), label)

    def _paint_subject_points(self, painter, draw_rect, content_rect):
        painter.save()
        painter.setClipRect(draw_rect.intersected(QRectF(content_rect)))
        for x,y,qx,qy,accepted in self._subject_points:
            p = QPointF(*self._norm_to_widget(draw_rect,x,y))
            q = QPointF(*self._norm_to_widget(draw_rect,qx,qy))
            painter.setPen(QPen(QColor('#23F531' if accepted else '#FF5252'),1))
            painter.drawLine(p,q)
            painter.drawEllipse(q,2.5,2.5)
        painter.restore()

    def _paint_tracking_diagnostics(self, painter, draw_rect, content_rect):
        visible = draw_rect.intersected(QRectF(content_rect))
        if visible.isEmpty():
            return
        painter.save()
        painter.setClipRect(visible)
        outside = 0
        editable = self.displayed_reference_regions() if self.edit_mode() == EDIT_MODE_REFERENCE_REGION else ()
        for index, (box, label, matched) in enumerate(self._reference_diagnostics):
            if index < len(editable):
                box = editable[index]
            color = QColor('#FFB703' if matched else '#FF5252')
            pen = QPen(color, 2)
            if not matched:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            if box and isinstance(box[0],(tuple,list)):
                polygon = self._widget_polygon(draw_rect,box)
                rect = polygon.boundingRect().intersected(visible)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                if rect.width() >= 1 and rect.height() >= 1:
                    painter.drawPolygon(polygon)
                    point = QPointF(rect.left()+5,rect.top()+painter.fontMetrics().ascent()+3)
                else:
                    label += ' · 画面外'
                    point = QPointF(visible.left()+8,visible.top()+20+outside*22)
                    outside += 1
                painter.drawText(point,label)
                continue
            rect = QRectF(draw_rect.left()+box[0]*draw_rect.width(),
                          draw_rect.top()+box[1]*draw_rect.height(),
                          (box[2]-box[0])*draw_rect.width(),
                          (box[3]-box[1])*draw_rect.height()).intersected(visible)
            if rect.width() < 1 or rect.height() < 1:
                # 裁切外仍保留编号，避免把未显示的失败区误认为成功。
                label += ' · 画面外'
                point = QPointF(visible.left()+8, visible.top()+20+outside*22)
                outside += 1
            else:
                fill = QColor(color)
                fill.setAlpha(36)
                painter.fillRect(rect, fill)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect)
                point = QPointF(rect.left()+5, rect.top()+painter.fontMetrics().ascent()+3)
            painter.drawText(point, label)
        painter.restore()

    def _norm_to_widget(self, draw_rect: QRectF, nx: float, ny: float) -> tuple[float, float]:
        x = draw_rect.left() + nx * draw_rect.width()
        y = draw_rect.top() + ny * draw_rect.height()
        return (x, y)

    def _widget_to_norm(self, draw_rect: QRectF, x: float, y: float) -> tuple[float, float]:
        if draw_rect.width() <= 0 or draw_rect.height() <= 0:
            return (0.5, 0.5)
        nx = (x - draw_rect.left()) / draw_rect.width()
        ny = (y - draw_rect.top()) / draw_rect.height()
        return (nx, ny)

    def _handle_position(self, box: NormalizedBox, handle: str) -> tuple[float, float]:
        l, t, r, b = box[0], box[1], box[2], box[3]
        cx = (l + r) * 0.5
        cy = (t + b) * 0.5
        if handle == "nw":
            return (l, t)
        if handle == "n":
            return (cx, t)
        if handle == "ne":
            return (r, t)
        if handle == "e":
            return (r, cy)
        if handle == "se":
            return (r, b)
        if handle == "s":
            return (cx, b)
        if handle == "sw":
            return (l, b)
        if handle == "w":
            return (l, cy)
        return (cx, cy)

    def _hit_handle(self, draw_rect: QRectF, box: NormalizedBox, wx: float, wy: float) -> str | None:
        for h in _CROP_HANDLES:
            nx, ny = self._handle_position(box, h)
            hx, hy = self._norm_to_widget(draw_rect, nx, ny)
            if (wx - hx) ** 2 + (wy - hy) ** 2 <= _HANDLE_HIT_RADIUS ** 2:
                return h
        return None

    def _is_inside_crop_box(self, draw_rect: QRectF, box: NormalizedBox, wx: float, wy: float) -> bool:
        """True if (wx, wy) is inside the crop rect (widget coords) and not on a handle."""
        if self._hit_handle(draw_rect, box, wx, wy) is not None:
            return False
        nx, ny = self._widget_to_norm(draw_rect, wx, wy)
        l, t, r, b = box[0], box[1], box[2], box[3]
        return l <= nx <= r and t <= ny <= b

    def _clamp_box(self, l: float, t: float, r: float, b: float) -> NormalizedBox:
        l, r = min(l, r), max(l, r)
        t, b = min(t, b), max(t, b)
        w = r - l
        h = b - t
        if w < _MIN_CROP_SIZE:
            r = l + _MIN_CROP_SIZE
        if h < _MIN_CROP_SIZE:
            b = t + _MIN_CROP_SIZE
        # 允许裁切框超出图像范围，但至少保留一小段与图像重叠，避免整块拖出后无法继续编辑。
        if r < _MIN_VISIBLE_OVERLAP:
            shift_x = _MIN_VISIBLE_OVERLAP - r
            l += shift_x
            r += shift_x
        elif l > 1.0 - _MIN_VISIBLE_OVERLAP:
            shift_x = l - (1.0 - _MIN_VISIBLE_OVERLAP)
            l -= shift_x
            r -= shift_x
        if b < _MIN_VISIBLE_OVERLAP:
            shift_y = _MIN_VISIBLE_OVERLAP - b
            t += shift_y
            b += shift_y
        elif t > 1.0 - _MIN_VISIBLE_OVERLAP:
            shift_y = t - (1.0 - _MIN_VISIBLE_OVERLAP)
            t -= shift_y
            b -= shift_y
        return (l, t, r, b)

    def _constrain_box_to_ratio_from_fixed_corner(
        self,
        fixed_l: float,
        fixed_t: float,
        fixed_r: float,
        fixed_b: float,
        moving_nx: float,
        moving_ny: float,
        handle: str,
        ratio: float,
    ) -> NormalizedBox:
        """Given fixed corner (opposite to handle) and moving point, return box with aspect ratio."""
        # 按两个轴的方向重建矩形，右上/左下角也必须固定各自的对角点。
        move_left = "w" in handle
        move_top = "n" in handle
        fixed_x = fixed_r if move_left else fixed_l
        fixed_y = fixed_b if move_top else fixed_t
        sx, sy = (-1 if move_left else 1), (-1 if move_top else 1)
        w = max(_MIN_CROP_SIZE, sx * (moving_nx - fixed_x))
        h = max(_MIN_CROP_SIZE, sy * (moving_ny - fixed_y))
        if ratio > 0:
            w = max(w, h * ratio)
            h = w / ratio
        moving_x, moving_y = fixed_x + sx * w, fixed_y + sy * h
        return self._clamp_box(min(fixed_x, moving_x), min(fixed_y, moving_y),
                               max(fixed_x, moving_x), max(fixed_y, moving_y))

    def _box_after_drag(
        self,
        start_box: NormalizedBox,
        handle: str,
        new_nx: float,
        new_ny: float,
        image_aspect: float,
    ) -> NormalizedBox:
        l, t, r, b = start_box[0], start_box[1], start_box[2], start_box[3]
        if self._ratio_free:
            if handle in ("nw", "n", "ne"):
                t = new_ny
            if handle in ("ne", "e", "se"):
                r = new_nx
            if handle in ("se", "s", "sw"):
                b = new_ny
            if handle in ("sw", "w", "nw"):
                l = new_nx
            return self._clamp_box(l, t, r, b)
        # Target ratio R is for crop in pixels: (r-l)*W / ((b-t)*H) = R => (r-l)/(b-t) = R/image_aspect.
        target_pixel_ratio = self._crop_ratio if self._crop_ratio is not None and self._crop_ratio > 0 else image_aspect
        ratio_norm = target_pixel_ratio / image_aspect if image_aspect > 0 else target_pixel_ratio
        # Corner handles: fix the opposite corner and constrain to ratio.
        if handle == "nw":
            return self._constrain_box_to_ratio_from_fixed_corner(r, b, r, b, new_nx, new_ny, "nw", ratio_norm)
        if handle == "ne":
            return self._constrain_box_to_ratio_from_fixed_corner(l, b, l, b, new_nx, new_ny, "ne", ratio_norm)
        if handle == "se":
            return self._constrain_box_to_ratio_from_fixed_corner(l, t, l, t, new_nx, new_ny, "se", ratio_norm)
        if handle == "sw":
            return self._constrain_box_to_ratio_from_fixed_corner(r, t, r, t, new_nx, new_ny, "sw", ratio_norm)
        # Edge handles: move the dragged edge, keep the opposite edge fixed,
        # adjust the perpendicular dimension symmetrically around box center
        # (consistent with editor_core.constrain_box_to_ratio).
        if handle == "n":
            new_h = max(b - new_ny, _MIN_CROP_SIZE, _MIN_CROP_SIZE / ratio_norm)
            req_w = new_h * ratio_norm
            cx = (l + r) * 0.5
            return self._clamp_box(cx - req_w * 0.5, b - new_h, cx + req_w * 0.5, b)
        if handle == "s":
            new_h = max(new_ny - t, _MIN_CROP_SIZE, _MIN_CROP_SIZE / ratio_norm)
            req_w = new_h * ratio_norm
            cx = (l + r) * 0.5
            return self._clamp_box(cx - req_w * 0.5, t, cx + req_w * 0.5, t + new_h)
        if handle == "e":
            new_w = max(new_nx - l, _MIN_CROP_SIZE, _MIN_CROP_SIZE * ratio_norm)
            req_h = new_w / ratio_norm if ratio_norm > 0 else new_w
            cy = (t + b) * 0.5
            return self._clamp_box(l, cy - req_h * 0.5, l + new_w, cy + req_h * 0.5)
        if handle == "w":
            new_w = max(r - new_nx, _MIN_CROP_SIZE, _MIN_CROP_SIZE * ratio_norm)
            req_h = new_w / ratio_norm if ratio_norm > 0 else new_w
            cy = (t + b) * 0.5
            return self._clamp_box(r - new_w, cy - req_h * 0.5, r, cy + req_h * 0.5)
        return start_box

    _CROP_DRAG_CENTER = "center"

    def _box_after_pan(
        self,
        start_box: NormalizedBox,
        dnx: float,
        dny: float,
    ) -> NormalizedBox:
        """Shift crop box by (dnx, dny) in normalized space, preserving size and allowing limited overscan."""
        l = start_box[0] + dnx
        t = start_box[1] + dny
        r = start_box[2] + dnx
        b = start_box[3] + dny
        return self._clamp_box(l, t, r, b)

    def _paint_crop_handles(self, painter, draw_rect: QRectF, content_rect) -> None:
        box = self._crop_effect_box
        if box is None:
            return
        l, t, r, b = box[0], box[1], box[2], box[3]
        path = QPainterPath()
        path.addRect(QRectF(
            draw_rect.left() + l * draw_rect.width(),
            draw_rect.top() + t * draw_rect.height(),
            (r - l) * draw_rect.width(),
            (b - t) * draw_rect.height(),
        ))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.drawPath(path)
        painter.setPen(QPen(QColor(0, 0, 0), 1))
        painter.drawPath(path)
        for h in _CROP_HANDLES:
            nx, ny = self._handle_position(box, h)
            hx, hy = self._norm_to_widget(draw_rect, nx, ny)
            hr = _HANDLE_HIT_RADIUS * 0.6
            painter.setBrush(QColor(255, 255, 255))
            painter.setPen(QPen(QColor(0, 0, 0), 1))
            painter.drawEllipse(QPointF(hx, hy), hr, hr)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if self._edit_modes.handle_press(event):
            if (
                event.button() == Qt.MouseButton.LeftButton
                and self._edit_modes.active_id() == EDIT_MODE_REFERENCE_REGION
            ):
                self._drag_probe.begin("reference_region")
            return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._crop_edit_mode
            and self._crop_effect_box is not None
        ):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._clear_crop_resolution()
            draw_rect = self._display_rect()
            if draw_rect is not None and draw_rect.width() > 0 and draw_rect.height() > 0:
                pos = event.position()
                hit = self._hit_handle(draw_rect, self._crop_effect_box, pos.x(), pos.y())
                if hit is not None:
                    self._dragging_handle = hit
                    self._drag_start_box = self._crop_effect_box
                    self.crop_drag_started.emit()
                    self._drag_probe.begin("crop_adjust")
                    self._begin_crop_resolution_drag(draw_rect)
                    event.accept()
                    return
                if self._is_inside_crop_box(draw_rect, self._crop_effect_box, pos.x(), pos.y()):
                    self._dragging_handle = self._CROP_DRAG_CENTER
                    self._drag_start_box = self._crop_effect_box
                    self._drag_start_pos = QPointF(pos)
                    self._has_pan = True
                    self.crop_drag_started.emit()
                    self._drag_probe.begin("crop_adjust")
                    event.accept()
                    return
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and getattr(self, "_dragging", False):
            self._drag_probe.begin("pan")

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        start = perf_counter()
        if self._edit_modes.handle_move(event):
            self._drag_probe.add_move_handler(elapsed_ms(start))
            return
        if self._dragging_handle is not None and self._drag_start_box is not None:
            draw_rect = self._display_rect()
            if draw_rect is not None and draw_rect.width() > 0 and draw_rect.height() > 0:
                pos = event.position()
                if self._dragging_handle == self._CROP_DRAG_CENTER and self._drag_start_pos is not None:
                    dnx = (pos.x() - self._drag_start_pos.x()) / draw_rect.width()
                    dny = (pos.y() - self._drag_start_pos.y()) / draw_rect.height()
                    new_box = self._box_after_pan(self._drag_start_box, dnx, dny)
                    self._crop_resolution_guide = None
                    self._crop_resolution_snapped = False
                else:
                    new_box = self._crop_resize_box(draw_rect, pos)
                self._set_crop_effect_box_no_update(new_box)
                self.crop_box_changed.emit(new_box)
                self.update()
            self._drag_probe.add_move_handler(elapsed_ms(start))
            event.accept()
            return
        super().mouseMoveEvent(event)
        if getattr(self, "_dragging", False):
            self.viewport_interacted.emit()
            self._drag_probe.add_move_handler(elapsed_ms(start))

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if self._edit_modes.handle_release(event):
            self._drag_probe.end()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._dragging_handle is not None:
            self._finish_crop_resolution_drag()
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_probe.end()

    def _paint_bird_overlay(self, painter, draw_rect: "QRectF", content_rect) -> None:
        bb = self._bird_box
        if bb is None:
            return
        bl = draw_rect.left() + bb[0] * draw_rect.width()
        bt = draw_rect.top() + bb[1] * draw_rect.height()
        br = draw_rect.left() + bb[2] * draw_rect.width()
        bbot = draw_rect.top() + bb[3] * draw_rect.height()
        bird_rect = QRectF(
            min(bl, br), min(bt, bbot),
            abs(br - bl), abs(bbot - bt),
        ).intersected(QRectF(content_rect))
        if bird_rect.width() < 1.0 or bird_rect.height() < 1.0:
            return

        fill = QColor("#A9DBFF")
        fill.setAlpha(96)
        painter.fillRect(bird_rect, fill)

        pen = QPen(QColor("#8BCBFF"))
        pen.setWidth(1)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        painter.drawRect(bird_rect)

    def _paint_crop_shade(self, painter, draw_rect: "QRectF", content_rect) -> None:
        cb = self._crop_effect_box
        if cb is None:
            return
        cl = draw_rect.left() + cb[0] * draw_rect.width()
        ct = draw_rect.top() + cb[1] * draw_rect.height()
        cr = draw_rect.left() + cb[2] * draw_rect.width()
        cbot = draw_rect.top() + cb[3] * draw_rect.height()
        crop_rect = QRectF(
            min(cl, cr), min(ct, cbot),
            abs(cr - cl), abs(cbot - ct),
        )
        visible_rect = draw_rect.intersected(QRectF(content_rect))
        crop_rect = crop_rect.intersected(visible_rect)
        if visible_rect.width() < 1.0 or visible_rect.height() < 1.0:
            return
        if crop_rect.width() < 1.0 or crop_rect.height() < 1.0:
            return

        shade_path = QPainterPath()
        shade_path.addRect(visible_rect)
        keep_path = QPainterPath()
        if self._crop_polygon:
            keep_path.addPolygon(self._widget_polygon(draw_rect, self._crop_polygon))
            keep_path.closeSubpath()
        else:
            keep_path.addRect(crop_rect)
        painter.fillPath(shade_path.subtracted(keep_path), QColor(0, 0, 0, self._crop_effect_alpha))

    def _paint_composition_grid(self, painter, draw_rect, content_rect):
        painter.save()
        if self._crop_polygon:
            clip = QPainterPath()
            clip.addPolygon(self._widget_polygon(draw_rect, self._crop_polygon))
            clip.closeSubpath()
            painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        super()._paint_composition_grid(painter, draw_rect, content_rect)
        painter.restore()


# ---------------------------------------------------------------------------
# Backward-compatible alias: code that imports PreviewCanvas from this module
# continues to work without changes.
# ---------------------------------------------------------------------------
PreviewCanvas = EditorPreviewCanvas  # type: ignore[misc]
