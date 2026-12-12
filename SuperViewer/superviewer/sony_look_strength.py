"""Camera RAW 品牌 LUT 强度：预览与导出共用已显影的 RGB16 端点。"""
from pathlib import Path

import numpy as np

from app_common.image_processing_types import check_cancelled
from image_denoise.adaptive_detail import ADAPTIVE_IDS
from image_denoise.shadow_chroma import adaptive_rgb8_rows


def validate_brand_strength(value):
    if not isinstance(value, (int, np.integer)) or not 0 <= value <= 100:
        raise ValueError("品牌风格 LUT 强度须为 0 到 100 的整数")
    return int(value)


def brand_rows(full, base, strength, *, display=False, adaptive=False, cancelled=None):
    """在已编码 sRGB 中按百分比混合，每个通道精确舍入到最近的 16 位值。"""
    strength = validate_brand_strength(strength)
    if strength != 100 and (base is None or base.shape != full.shape or base.dtype != np.uint16):
        raise ValueError("品牌风格 LUT 缺少匹配的 16 位底图")
    if 0 < strength < 100:
        import cv2
        from image_denoise.metal_mix import mix_band
    high_byte = display and not adaptive

    def read_rows(rows):
        if 0 < strength < 100:
            if full[rows].size >= 1024 * 1024:
                mixed = mix_band(base[rows], full[rows], strength, high_byte)
                if mixed is not None:
                    return mixed
            # 加权和小于 2^23，整数系数与半档偏移能精确表示，避免 uint16 乘法溢出。
            weighted = cv2.addWeighted(base[rows], 100 - strength, full[rows], strength, 50, dtype=cv2.CV_32S)
            # 显示取 16 位母片的高 8 位，合并两次整数除法以免反复复制整张照片。
            divisor = 25600 if high_byte else 100
            band = np.empty(weighted.shape, dtype=np.uint8 if high_byte else np.uint16)
            np.floor_divide(weighted.view(np.uint32), np.uint32(divisor), out=band, casting="unsafe")
            return band
        band = full[rows] if strength == 100 else base[rows]
        if high_byte:
            high = np.empty(band.shape, dtype=np.uint8)
            np.right_shift(band, 8, out=high, casting="unsafe")
            return high
        return band

    if display and adaptive:
        # 对最终强度混合后的 RGB16 做一次联合量化，避免先量化两个端点再混合。
        yield from adaptive_rgb8_rows(full.shape, read_rows, cancelled=cancelled)
        return
    # 常规路径以约 3 MP 为一批提交到 Metal，CPU 回退沿用有界行缓冲区。
    height = 128
    if 0 < strength < 100:
        from image_denoise.metal_mix import available
        if available():
            height = max(1, 3_000_000 // full.shape[1])
    for y in range(0, full.shape[0], height):
        check_cancelled(cancelled)
        rows = slice(y, y + height)
        yield rows, read_rows(rows)


def result_rows(folder, record, *, strength=None, display=False, cancelled=None):
    """旧成片及 CLI 单次渲染直接读取已保存像素，交互预览可以从端点重算任意强度。"""
    folder = Path(folder)
    full = np.load(folder / "pixels.npy", mmap_mode="r", allow_pickle=False)
    if full.shape != (record["height"], record["width"], 3) or full.dtype != np.uint16:
        raise ValueError("外观预览与显影尺寸不符")
    base = None
    amount = 100
    stored = record.get("brand_lut_strength", 100)
    if strength is not None and validate_brand_strength(strength) != stored:
        if not record.get("brand_base") or stored != 100:
            raise ValueError("此成片缺少品牌风格 LUT 端点，请重新显影")
        base = np.load(folder / "brand-base.npy", mmap_mode="r", allow_pickle=False)
        amount = strength
    return brand_rows(full, base, amount, display=display, cancelled=cancelled,
                      adaptive=record.get("denoise_detail_preset") in ADAPTIVE_IDS)
