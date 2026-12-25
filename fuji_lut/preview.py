"""在合成色卡副本上重建相机 JPEG 和 EXIF 缩略图，保留显影所需的原机参数。"""
from io import BytesIO
import struct

import numpy as np
from PIL import Image

from .chart import COLS, ROWS, targets


def _thumbnail(jpeg):
    """定位富士原生 APP1 的 IFD1，所有偏移均以 TIFF 头为基准。"""
    if (jpeg[:4] != b"\xff\xd8\xff\xe1" or jpeg[6:16] != b"Exif\0\0II*\0"):
        raise ValueError("无法识别富士 JPEG 的 EXIF 段。")
    end = 4 + struct.unpack_from(">H", jpeg, 4)[0]
    if end > len(jpeg):
        raise ValueError("色卡 EXIF 段不完整。")
    tiff = jpeg[12:end]
    first, = struct.unpack_from("<I", tiff, 4)
    count, = struct.unpack_from("<H", tiff, first)
    second, = struct.unpack_from("<I", tiff, first + 2 + 12 * count)
    entries, = struct.unpack_from("<H", tiff, second)
    offset = length = length_field = 0
    for i in range(entries):
        pos = second + 2 + 12 * i
        tag, kind, count, value = struct.unpack_from("<HHII", tiff, pos)
        if kind == 4 and count == 1:
            if tag == 0x0201:
                offset = value
            elif tag == 0x0202:
                length, length_field = value, 12 + pos + 8
    if (not first < second < second + 2 + 12 * entries + 4 <= offset
            or length < 4 or offset + length > len(tiff) or tiff[offset:offset + 2] != b"\xff\xd8"):
        raise ValueError("色卡缩略图位置无效。")
    return 12 + offset, length, length_field, end


def thumbnail_bytes(jpeg):
    start, size, _, _ = _thumbnail(jpeg)
    return jpeg[start:start + size]


def grid(seed, width, height):
    """与感光区写入共用同一排列及整数坐标规则，预览保留机型原生比例。"""
    rgb, order = targets(seed)
    tiles = np.rint(rgb[order] * 255).astype(np.uint8).reshape(ROWS, COLS, 3)
    return tiles[(np.arange(height) * ROWS // height)[:, None], (np.arange(width) * COLS // width)[None, :]]


def thumbnail_grid(seed, body):
    width, height = 160, 120
    rows = width * body.aspect[1] // body.aspect[0]
    canvas = np.zeros((height, width, 3), np.uint8)
    top = (height - rows) // 2
    canvas[top:top + rows] = grid(seed, width, rows)
    return canvas


def _encode(pixels, quality):
    out = BytesIO()
    Image.fromarray(pixels).save(out, "JPEG", quality=quality, subsampling=1)
    return out.getvalue()


def replace_previews(data, seed, body):
    """仅改写已解析的原生 RAF 副本。RAW 目录与感光数据整体平移，内部偏移保持不变。"""
    start, size, meta, meta_size, base, raw_size = struct.unpack_from(">6I", data, 84)
    if (start != 148 or not 0 < size <= meta - start or base != meta + meta_size
            or base + raw_size != len(data)):
        raise ValueError("无法重排此 RAF 的预览区。")
    jpeg = data[start:start + size]
    offset, _, field, end = _thumbnail(jpeg)
    thumb = _encode(thumbnail_grid(seed, body), 81)
    large = _encode(grid(seed, *body.preview_size), 95)
    # 保持 EXIF 为第一个标记，去掉编码器写入的 JFIF，清空旧缩略图和填充区。
    if offset + len(thumb) > end or large[:4] != b"\xff\xd8\xff\xe0":
        raise ValueError("无法写入色卡缩略图。")
    preview = jpeg[:offset] + thumb + bytes(end - offset - len(thumb))
    struct.pack_into("<I", preview, field, len(thumb))
    preview.extend(large[4 + struct.unpack_from(">H", large, 4)[0]:])
    # 保持相机的 512 字节对齐方式，不能让大预览覆盖 RAF 目录。
    new_base = ((start + len(preview) + meta_size + 511) // 512) * 512
    new_meta = new_base - meta_size
    data[start:meta] = preview + bytes(new_meta - start - len(preview))
    struct.pack_into(">4I", data, 88, len(preview), new_meta, meta_size, new_base)
