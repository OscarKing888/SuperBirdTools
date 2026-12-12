"""用原分辨率采样估计平坦区噪声，给出可继续手调的起点。"""
from __future__ import annotations

import math
import numpy as np

from .blend import _LUMA

# 机型只提供保守的 ISO 起点。不同尺寸 RAW、不同曝光的实际噪声仍由本张像素决定。
_STARTS = {"ILCE-1M2": (60, 800, 5.0), "ILCE-7CM2": (60, 800, 4.5)}


def camera_exposure(raw):
    import tifffile

    with tifffile.TiffFile(raw) as tif:
        tags = tif.pages[0].tags
        model = str(tags.valueof("Model", "")).strip()
        exif = tags.valueof("ExifTag", {}) or {}
        raw_iso = exif.get("ISOSpeedRatings", exif.get("PhotographicSensitivity", 0))
        if isinstance(raw_iso, (list, tuple)):
            raw_iso = next(iter(raw_iso), 0)
        try:
            iso = int(raw_iso)
        except (TypeError, ValueError, OverflowError):
            iso = 0
    return model, iso


def measure(rgb):
    """均匀取小块，无缩图。用相邻像素差的中位绝对偏差和较大间隔反差区分噪声与纹理。"""
    h, w = rgb.shape[:2]
    side = min(48, h, w)
    if side < 8:
        raise ValueError("照片太小，无法测量暗部噪声")
    ys = np.linspace(0, h - side, min(16, h // side), dtype=int)
    xs = np.linspace(0, w - side, min(20, w // side), dtype=int)
    samples = np.stack([rgb[y:y + side, x:x + side] for y in ys for x in xs]).astype(np.float32)
    samples *= 255
    y = samples @ _LUMA
    light = np.median(y, axis=(1, 2))

    def deviation(channel):
        diff = channel[:, :, 2:] - channel[:, :, :-2]
        centered = diff - np.median(diff, axis=(1, 2), keepdims=True)
        return np.median(np.abs(centered), axis=(1, 2)) * 1.0484

    noise = deviation(y)
    chroma = (deviation(samples[..., 0] - y) + deviation(samples[..., 2] - y)) / 2
    contrast = np.median(np.abs(y[:, 6:, 6:] - y[:, :-6, :-6]), axis=(1, 2))
    detail = np.maximum(0, contrast - 1.35 * noise)
    valid = (light >= 6) & (light < 245)
    dark = valid & (light <= 92)
    pool = dark if dark.sum() >= 6 else valid
    if pool.any():
        flat = pool & (detail <= np.percentile(detail[pool], 35))
        sigma = float(np.median(noise[flat]))
        color = float(np.median(chroma[flat]))
    else:
        sigma = color = 0.
    return sigma, color, float((light < 48).mean()), float((detail > 1.6).mean())


def recommend(rgb, model, iso):
    sigma, color, dark, texture = measure(rgb)
    base, nominal, step = _STARTS.get(model, (60, 800, 4.5))
    stops = math.log2(max(50, min(102400, iso or nominal)) / nominal)
    # 暗而干净的场景只做小幅修正，避免将黑色羽毛当作曝光不足。
    measured = float(np.clip((sigma - 2) * 2.5, -8, 12))
    amount = base + step * stops + measured + dark * min(sigma, 5) - texture * 7
    luma = int(np.clip(round(amount), 30, 88))
    chroma = int(np.clip(round(96 + min(color, 6) + stops * .8), 88, 100))
    sharpen = int(np.clip(round(40 + texture * 5 - max(0, luma - 64) * .42), 30, 45))
    iso_label = f"ISO {iso}" if iso else "ISO 未记录"
    description = (f"{model or 'RAW'} · {iso_label} · 平坦区亮度波动 {sigma:.2f}/255 · 暗部 {dark:.0%} · "
                   f"纹理 {texture:.0%} · 推荐亮度 {luma}%、彩噪 {chroma}%、锐化 {sharpen}")
    return dict(model=model, iso=iso, luma=luma, chroma=chroma, sharpen=sharpen, description=description)
