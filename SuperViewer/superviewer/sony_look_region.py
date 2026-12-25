"""优先预览的局部裁片只作主图叠层，不作为最终输出或编辑底图。"""
from __future__ import annotations

from functools import partial
import logging
import math

import numpy as np

from image_denoise.adaptive_detail import adaptive_pixels
from image_denoise.blend import blend_prediction
from image_denoise.priority import PriorityRegion
from image_denoise.types import DenoiseCancelled, check_cancelled
from .sony_look_strength import brand_rows

_LOG = logging.getLogger(__name__)


def region_bounds(shape, viewport, focus=None):
    """视口范围以朝向校正后的图像为单位。适应窗口时优先计算鸟体、焦点或中心细节。"""
    h, w = shape[:2]
    if len(viewport) != 4 or any(not math.isfinite(v) or not 0 <= v <= 1 for v in viewport):
        raise ValueError("无效的可见区域")
    x1, y1, x2, y2 = viewport
    dx, dy = x2 - x1, y2 - y1
    if dx <= 0 or dy <= 0:
        raise ValueError("可见区域为空")
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    if dx > .95 and dy > .95 and focus:
        cx, cy = focus
    # 视口边缘可能落在像素内部，向外取整才能覆盖放大后的整个可见区域。
    width = min(1536, math.ceil(w * x2) - math.floor(w * x1))
    height = min(1120, math.ceil(h * y2) - math.floor(h * y1))
    left, top = min(w - width, max(0, round(w * cx - width / 2))), min(h - height, max(0, round(h * cy - height / 2)))
    return left, top, left + width, top + height


def priority_preview(source, raw, strengths, sharpen, stages, brand, strength, viewport, apply_layer):
    from bird_sharpness.focus import default_focus_box

    h, w = source.shape[:2]
    if h * w < 3_000_000:
        return None
    focus = stages.mask.focus if stages.mask else None
    if not focus and viewport[2] - viewport[0] > .95 and viewport[3] - viewport[1] > .95:
        box = default_focus_box(str(raw), w, h)
        if box:
            focus = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    rect = region_bounds(source.shape, viewport, focus)
    x1, y1, x2, y2 = rect
    # 32 像素分区增强 + 每层 20 像素暗部校正 + 26 像素显示量化。
    halo = 136 if stages.layers.active_pp else 112
    bounds = max(0, x1 - halo), max(0, y1 - halo), min(w, x2 + halo), min(h, y2 + halo)
    left, top, right, bottom = bounds
    area = np.s_[top:bottom, left:right]
    layers = stages.layers
    stop = stages.stop

    def ready(prediction):
        try:
            check_cancelled(stop)
            alpha = stages.mask.alpha if stages.mask else None
            if alpha is not None:
                alpha = alpha[area]
            if sharpen is not None:
                rgb = adaptive_pixels(source[area], prediction, sharpen, strengths=strengths, cancelled=stop,
                                      subject=alpha if layers.protect_detail else None, background=layers.background,
                                      features=tuple((x-left, y-top, r) for x, y, r in stages.features))
            else:
                mixed = blend_prediction(source[area], prediction, *strengths, cancelled=stop)
                rgb = np.rint(mixed * 65535).astype(np.uint16)
            apply = partial(apply_layer, adaptive=sharpen is not None, stop=stop)
            if layers.base_lut:
                rgb = apply(rgb, stages.base_table or layers.base_lut, layers.base_strength)
            if layers.active_pp:
                from .sony_pp import cube
                original = stages.pp_original[area] if stages.pp_original is not None else rgb
                rgb = apply(rgb, cube(layers.pp.params), 100)
                if layers.pp.strength < 100:
                    for rows, band in brand_rows(rgb, original, layers.pp.strength, cancelled=stop):
                        rgb[rows] = band
            if brand and strength:
                rgb = apply(rgb, brand, strength, layers=layers, alpha=alpha)
            frame = np.empty(rgb.shape, dtype=np.uint8)
            for rows, band in brand_rows(rgb, None, 100, display=True, adaptive=sharpen is not None, cancelled=stop):
                frame[rows] = band
            patch = frame[y1 - top:y2 - top, x1 - left:x2 - left]
            temp = stages.workspace / "partial-tmp.npz"
            np.savez(temp, image=patch, bounds=rect, size=(w, h))
            temp.replace(stages.workspace / "partial.npz")
        except DenoiseCancelled:
            raise
        except Exception as exc:
            # 可见区域失败不能让一张本能正常导出的照片失败或触发显卡重试。
            _LOG.warning("跳过局部预览：%s", exc)

    return PriorityRegion(bounds, ready)
