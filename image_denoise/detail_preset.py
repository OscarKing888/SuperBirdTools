"""60% 亮度、98% 彩噪降噪后的细节增强预设。"""
from __future__ import annotations

import numpy as np

from app_common.image_processing_types import check_cancelled


PRESET_ID = "denoise-detail-60-98-v1"
STRENGTHS = (60, 98)


def detail_recipe():
    from app_common.photo_edit.model import AdjustmentStep, Recipe

    recipe = Recipe()
    recipe.camera.update(contrast=-37.0, highlights=-14, sharpenAmount=90,
                         sharpenRadius=2.4, sharpenDetail=25, sharpenMasking=12, noiseLuminance=4)
    # 沿用验证样片配方的步骤编号，使导出的参数与原配方具有相同指纹。
    recipe.steps.append(AdjustmentStep("brightnessContrast", {
        "brightness": 47.0, "contrast": 100.0, "legacy": False,
    }, id="ca41c3bee4e04ae7b9c74258af0e6df9"))
    return recipe


def apply_detail_preset(pixels, *, cancelled=None):
    """在独立的 RGB16 降噪母片上就地回写细节结果，沿用 TIFF 底图的显色和舍入。"""
    from app_common.image_pixels import _array_to_srgb, srgb_profile
    from app_common.photo_edit.native import render_pixels
    from app_common.photo_edit.pipeline import check_memory

    height, width = pixels.shape[:2]
    check_memory(width, height)
    profile = srgb_profile()
    rgba = np.empty((height, width, 4), np.float32)
    rgba[..., 3] = 1
    # 与重新打开 16 位 sRGB TIFF 共用色彩管理，仅按行限制转换缓冲；空间滤镜仍处理全幅。
    for row in range(0, height, 256):
        check_cancelled(cancelled)
        band = slice(row, row + 256)
        rgba[band, :, :3] = _array_to_srgb(pixels[band], profile).rgb
    rendered = render_pixels(rgba, detail_recipe(), cancelled=cancelled)
    del rgba
    for row in range(0, height, 256):
        check_cancelled(cancelled)
        band = slice(row, row + 256)
        pixels[band] = np.rint(np.clip(rendered[band, :, :3], 0, 1) * 65535)
    return pixels
