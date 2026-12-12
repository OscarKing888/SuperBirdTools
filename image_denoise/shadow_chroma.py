"""自适应预设的输出色差控制。所有阈值均以 sRGB 的 8 位灰阶表示。"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import os

import numpy as np

from .adaptive_detail import _smoothstep
from .blend import _LUMA
from .types import check_cancelled


_SCALE = 257
_RADIUS = 5
_SUPPORT = 2 * _RADIUS
_BIAS_RADIUS = 20
_BAND_PIXELS = 1024 * 1024


def _bands(shape, process, halo, cancelled):
    """按序交付中心区域。限制在途条带数，防止慢速接收方积压全幅副本。"""
    height, width = shape[:2]
    rows = max(64, _BAND_PIXELS // width)
    workers = min(5, os.cpu_count() or 1, (height + rows - 1) // rows)

    def render(top):
        check_cancelled(cancelled)
        start = max(0, top - halo)
        pixels = process(slice(start, min(height, top + rows + halo)))
        check_cancelled(cancelled)
        return slice(top, top + rows), pixels[top - start:top - start + rows]

    if workers == 1:
        for top in range(0, height, rows):
            yield render(top)
        return
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="shadow-chroma") as pool:
        pending = deque()
        for top in range(0, height, rows):
            if len(pending) == workers:
                yield pending.popleft().result()
            check_cancelled(cancelled)
            pending.append(pool.submit(render, top))
        for future in pending:
            check_cancelled(cancelled)
            yield future.result()


def _neighborhood(pixels):
    import cv2

    # 比较三个通道的小区域均值，区别平坦区的零散颗粒与真实纹理、等亮度色边。
    mean = cv2.blur(pixels, (5, 5))
    spread = cv2.dilate(mean, None, iterations=4) - cv2.erode(mean, None, iterations=4)
    r, g, b = cv2.split(mean)
    dr, dg, db = cv2.split(spread)
    return g, np.maximum(np.maximum(dr, dg), db), np.maximum(cv2.absdiff(r, g), cv2.absdiff(b, g))


def _color_residual(pixels):
    import cv2

    size = 2 * _RADIUS + 1
    # 两次局部平均让离中心越远的样本权重越低。亮度和色彩边界另由掩模保护。
    mean = cv2.blur(cv2.blur(pixels, (size, size)), (size, size))
    r, g, b = cv2.split(cv2.subtract(mean, pixels, dtype=cv2.CV_32F))
    y = r * _LUMA[0] + g * _LUMA[1] + b * _LUMA[2]
    r -= y
    g -= y
    b -= y
    return np.maximum(np.abs(r), np.abs(b)), (r, g, b)


def _clean_band(styled, base):
    import cv2

    def fade(values, low, high):
        return 1 - _smoothstep(values.astype(np.float32, copy=False), low * _SCALE, high * _SCALE)

    light, spread, cast = _neighborhood(styled)
    weight = fade(light, 48, 84) * fade(spread, 1.45, 2.55) * fade(cast, 8, 15)
    if not weight.any():
        return styled
    # 非线性色表会把残留亮度颗粒映射成色斑。只衰减新增的色差能量，
    # 保留 LUT 产生的局部平均颜色和亮度，不对恒等或去色 LUT 重复降噪。
    peak, correction = _color_residual(styled)
    before = _color_residual(base)[0]
    ratio = np.minimum(before / np.maximum(peak, 1), 1)
    weight *= .90 * (1 - ratio * ratio)
    weight *= fade(cv2.dilate(peak, None, iterations=_SUPPORT), 1, 1.8)
    channels = cv2.split(styled)
    for channel in channels:
        weight[channel < 2 * _SCALE] = 0
    for channel, change in zip(channels, correction):
        channel[:] = np.clip(channel + np.rint(change * weight), 0, 65535)
    return cv2.merge(channels)


def suppress_lut_chroma(styled, base, *, cancelled=None):
    """只在生成自适应预设的完整 LUT 端点时调用，滑块混合可直接复用。"""
    check_cancelled(cancelled)
    result = np.empty_like(styled)

    def process(area):
        return _clean_band(styled[area], base[area])

    for rows, pixels in _bands(styled.shape, process, 2 * _SUPPORT, cancelled):
        result[rows] = pixels
    return result


def _rgb8(pixels):
    import cv2

    # 16 位母片不变。非暗部、纹理、饱和色、纯色和光滑渐变保留逐通道最近舍入。
    nearest = cv2.convertScaleAbs(pixels, alpha=1 / _SCALE)
    light, spread, cast = _neighborhood(pixels)
    flat = ((spread <= 2 * _SCALE) & (cast < 12 * _SCALE)
            & (light >= 4 * _SCALE) & (light <= 58 * _SCALE))
    if not flat.any():
        return nearest
    grain = cv2.absdiff(cv2.extractChannel(pixels, 1), light)
    flat &= cv2.dilate(grain, None, iterations=2) > _SCALE // 2

    # e 是最近舍入的三个有符号误差，范围 [-128, 128]。最多改一个通道一级，
    # 只在 7·Σ(e²) - (Σe)² 下降时改，减少三个通道朝相反方向舍入造成的伪彩。
    # 上调最大误差或下调最小误差的收益相同时保留原色。
    r, g, b = cv2.split(cv2.addWeighted(pixels, 1, nearest, -_SCALE, 0, dtype=cv2.CV_16S))
    low = np.minimum(np.minimum(r, g), b)
    high = np.maximum(np.maximum(r, g), b)
    total = r + g + b
    up = 7 * high - total
    down = total - 7 * low
    gain = np.maximum(up, down) - 3 * _SCALE
    eligible = flat & (gain > 0)
    if not eligible.any():
        return nearest
    size = 2 * _BIAS_RADIUS + 1
    # 当三个通道本来就朝相近方向舍入，额外调整的收益很低。用局部平均
    # 误差跨度平滑收紧条件，避免暗部渐变经过整数色阶时颗粒突然消失。
    separation = cv2.blur(high - low, (size, size))
    gain -= 8 * np.maximum(0, 112 - separation)
    channels = cv2.split(nearest)
    for channel, error in zip(channels, (r, g, b)):
        step = (eligible & (up > down) & (error == high)).astype(np.int16)
        step -= eligible & (down > up) & (error == low)
        # 暗色恰好落在两个色阶之间时，同向舍入会积累成偏色。先估计候选
        # 结果相对母片的局部平均误差，超过约 0.08 灰阶时收紧同向修正。
        bias = cv2.blur(step * _SCALE - error, (size, size))
        penalty = 12 * np.maximum(0, bias * step - 20)
        channel[:] = channel + step * (gain > penalty)
    return cv2.merge(channels)


def adaptive_rgb8_rows(shape, read_rows, *, cancelled=None):
    """主图和 8 位 PNG 从同一 RGB16 母片转换，包含局部均值和极值的上下文。"""
    from .metal_mix import shadow_band, verified_shadow

    fast = shape[0] * shape[1] >= 512 * 1024 and verified_shadow()

    def convert(rows):
        pixels = read_rows(rows)
        if fast:
            output = shadow_band(pixels)
            if output is not None:
                return output
        return _rgb8(pixels)

    # 5×5 均值及其半径 4 的极值占 6 像素，再加候选舍入的局部偏差窗口。
    return _bands(shape, convert, 6 + _BIAS_RADIUS, cancelled)
