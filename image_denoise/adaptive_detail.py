"""在 NAFNet 的全强度预测引导下，只锐化有结构的亮度细节。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os

import numpy as np

from .blend import _LUMA, blend_prediction
from .detail_preset import STRENGTHS
from .types import check_cancelled


PREVIOUS_ADAPTIVE_ID = "denoise-adaptive-60-98-v1"
ADAPTIVE_ID = "denoise-adaptive-60-98-v2"
DEFAULT_SHARPEN = 40
# 最长滤波路径为两次半径 8 的高斯，色差均值与边界保护各占 6 像素。
_HALO = 16
_BAND_PIXELS = 768 * 1024


def _smoothstep(x, start, end):
    t = np.clip((x - start) / (end - start), 0, 1)
    return t * t * (3 - 2 * t)


def _refine_shadow_chroma(rgb, structure, flat, residual):
    import cv2

    # 只在模型确认平坦的暗部扩大色差的采样范围。整个窗口内都没有细色线
    # 才使用大窗口，避免等亮度的彩色边界向两侧渗色。亮度仍用原来的 dy。
    if not np.any((structure < .10) & (flat > 0)):
        return
    wide = cv2.blur(rgb, (13, 13))
    wide -= rgb
    wide -= (wide @ _LUMA)[..., None]
    peak = np.maximum(np.abs(wide[..., 0]), np.abs(wide[..., 2]))
    clear = 1 - _smoothstep(cv2.dilate(peak, None, iterations=6), .45, 1.1)
    clear *= 1 - _smoothstep(structure, .025, .10)
    wide -= residual
    wide *= (.85 * clear)[..., None]
    residual += wide


def _enhance(rgb, prediction, amount):
    import cv2

    def blur(channel, sigma):
        # 显式限定卷积范围，保证不同 OpenCV 版本均不越过条带上下文。
        size = 2 * round(4 * sigma) + 1
        return cv2.GaussianBlur(channel, (size, size), sigma)

    # 使用显示 sRGB 的 0–255 作为阈值单位，全程保留浮点精度。
    guide = (prediction @ _LUMA) * 255
    rgb *= 255
    y = rgb @ _LUMA
    # 根据模型仍能辨认的中频能量区分墙面、纤维和强边缘。
    band = blur(guide, .82) - blur(guide, 2)
    structure = np.sqrt(blur(band * band, 2))
    flat = (1 - _smoothstep(structure, .04, .30)) * (1 - _smoothstep(blur(y, 2), 45, 115))

    # 暗平坦区额外压低亮度颗粒与色斑。即使亮度相同，也要保护彩色边界。
    residual = blur(rgb, 1.75) - rgb
    dy = residual @ _LUMA
    residual -= dy[..., None]
    chroma = np.maximum(np.abs(residual[..., 0]), np.abs(residual[..., 2]))
    _refine_shadow_chroma(rgb, structure, flat, residual)
    residual *= (flat * (1 - _smoothstep(chroma, 1.5, 5)))[..., None]
    delta = .4 * flat * dy
    if amount:
        # 用窄频带提取纤维，抑制最细的随机颗粒。强边缘单独限幅，避免明暗光晕。
        signal = y + .15 * (y - guide)
        fine = 1.25 * (blur(signal, .66) - blur(signal, 1.58)) - .24 * (y - blur(y, .62))
        edge = _smoothstep(structure, 2, 7)
        detail = fine * (1 - edge) + 1.05 * (y - blur(y, 1.6)) * edge
        detail *= _smoothstep(structure, .08, .4) * (amount / DEFAULT_SHARPEN)
        lower = np.maximum(cv2.erode(y, None, iterations=2) - y - 2, -18)
        upper = np.minimum(cv2.dilate(y, None, iterations=2) - y + 2, 18)
        delta += np.clip(detail, lower, upper)
    rgb += residual
    # 等量移动三个通道，遇到饱和边缘时缩小亮度变化，防止逐通道截断造成偏色。
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    delta = np.clip(delta, -np.minimum(np.minimum(r, g), b), 255 - np.maximum(np.maximum(r, g), b))
    rgb += delta[..., None]
    np.clip(rgb, 0, 255, out=rgb)
    return rgb


def adaptive_pixels(source, prediction, amount, *, cancelled=None):
    """复用只读的原片和全强度预测。锐化为 0 时依然执行平坦暗部降噪。"""
    if type(amount) is not int or not 0 <= amount <= 100:
        raise ValueError("自适应锐化范围为 0–100")
    check_cancelled(cancelled)
    height, width = source.shape[:2]
    rows = max(64, _BAND_PIXELS // width)
    workers = min(5, os.cpu_count() or 1, (height + rows - 1) // rows)
    output = np.empty(source.shape, np.uint16)

    def render_bands(first):
        for top in range(first * rows, height, workers * rows):
            check_cancelled(cancelled)
            start = max(0, top - _HALO)
            band = slice(start, min(top + rows + _HALO, height))
            guide = prediction[band]
            mixed = blend_prediction(source[band], guide.copy(), *STRENGTHS, cancelled=cancelled)
            result = _enhance(mixed, guide, amount)
            check_cancelled(cancelled)
            center = result[top - start:top - start + rows]
            np.multiply(center, 257, out=center)
            np.rint(center, out=output[top:top + rows], casting="unsafe")

    if workers == 1:
        render_bands(0)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="denoise-detail") as pool:
            list(pool.map(render_bands, range(workers)))
    return output
