"""从一次全幅模型预测中分别混合显示 RGB 的亮度和色差。"""
from __future__ import annotations

import numpy as np

from .types import check_cancelled


_LUMA = np.array((0.2126, 0.7152, 0.0722), dtype=np.float32)


def blend_prediction(source, prediction, luma_strength, chroma_strength, *, cancelled=None):
    """把结果写入可写的独立预测缓冲区。输入为 [0, 1] FP32 RGB。"""
    if luma_strength == chroma_strength == 0:
        return source
    if luma_strength == chroma_strength == 100:
        return prediction
    luma, chroma = luma_strength / 100, chroma_strength / 100
    for row in range(0, len(source), 128):
        check_cancelled(cancelled)
        band = slice(row, row + 128)
        original, result = source[band], prediction[band]
        if luma_strength == chroma_strength:
            # 保留旧单滑块的运算顺序和 FP32 舍入。
            result *= luma
            result += original * (1 - luma)
            continue
        delta = result - original
        delta_y = delta @ _LUMA
        result[:] = original + chroma * delta
        result += ((luma - chroma) * delta_y)[..., None]
        # 极饱和彩色像素的独立混合值可能越界。只压缩这些像素的色差，保持目标亮度和色相。
        # 三通道逐元素比较，避免每个像素都走通用轴归约。
        red, green, blue = result[..., 0], result[..., 1], result[..., 2]
        low = np.minimum(np.minimum(red, green), blue)
        high = np.maximum(np.maximum(red, green), blue)
        outside = (low < 0) | (high > 1)
        if outside.any():
            rgb = result[outside]
            y = np.clip(rgb @ _LUMA, 0, 1)
            floor = y / np.maximum(y - low[outside], 1e-12)
            ceiling = (1 - y) / np.maximum(high[outside] - y, 1e-12)
            scale = np.minimum(1, np.minimum(floor, ceiling))
            result[outside] = np.clip(y[:, None] + (rgb - y[:, None]) * scale[:, None], 0, 1)
    return prediction
