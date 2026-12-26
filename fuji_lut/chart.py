"""采集靶、回读质检和 SuperViewer 色表。采样坐标均相对于本机型全尺寸成片。"""
from __future__ import annotations

from io import BytesIO
import struct
from pathlib import Path
import warnings

import numpy as np
from PIL import Image

from .models import BODIES, XM5, check_model, model_name

SIZE = 33
NODES = SIZE ** 3
ROWS, COLS = 160, 240
HELD = 1800
MAX_JPEG = 128 << 20
FILMS = {
    # USB 显影参数与回传 JPEG 的富士 MakerNote 是两套编号。
    "REALA ACE": (0x14, 0xB00),
    "PROVIA": (1, 0),
    "Classic Chrome": (11, 0x600),
    "Classic Neg": (17, 0x800),
    "ASTIA": (3, 0x120),
    "Velvia": (2, 0x200),
    "PRO Neg Hi": (4, 0x501),
    "PRO Neg Std": (5, 0x500),
    "Nostalgic Neg": (19, 0xA00),
    "ETERNA": (16, 0x700),
    "ETERNA Bleach Bypass": (18, 0x900),
    # 黑白及棕褐色用 Saturation 判定，不能把 0x501 当成 PRO Neg Hi。
    "ACROS": (12, 0x500),
    "ACROS + Ye": (13, 0x502),
    "ACROS + R": (14, 0x501),
    "ACROS + G": (15, 0x503),
    "Monochrome": (6, 0x300),
    "Monochrome + Ye": (7, 0x302),
    "Monochrome + R": (8, 0x301),
    "Monochrome + G": (9, 0x303),
    "Sepia": (10, 0x310),
}
MONO = {film for film, (code, _) in FILMS.items() if 6 <= code <= 10 or 12 <= code <= 15}
MONO_TAGS = {FILMS[film][1]: film for film in MONO}
COLOR_TAGS = {value: film for film, (_, value) in FILMS.items() if film not in MONO}


class DynamicRangeMismatch(ValueError):
    """机身回传没有按 DR100 显影。"""


def targets(seed):
    """前 35937 行按 .cube 红轴最快排列，其余为独立检查色和重复灰阶。"""
    b, g, r = np.indices((SIZE,) * 3).reshape(3, -1)
    grid = np.column_stack((r, g, b)) / (SIZE - 1)
    rng = np.random.default_rng(seed)
    verify = rng.uniform(0, 1, (HELD, 3))
    neutral = np.repeat(np.resize([0.22, 0.5, 0.78], (ROWS * COLS - NODES - HELD, 1)), 3, axis=1)
    # 随机打散，错位、其它批次以及误用内嵌预览不能蒙混通过。
    return np.vstack((grid, verify, neutral)), rng.permutation(ROWS * COLS)


def centers(span, count):
    return np.floor((np.arange(count) + 0.5) * span / count).astype(int)


def read_cells(pixels, order, radius=3):
    """仅读每个色块的中心区域，避开锐化、插值和 JPEG 色度采样边缘。"""
    h, w = pixels.shape[:2]
    if w < 3600 or h < 2400 or min(abs(w / h - ratio) for ratio in (3 / 2, 4 / 3)) > .001:
        raise ValueError("请用全尺寸横向成片（X 系列 3:2，GFX 4:3），关闭裁切和缩放。")
    y, x = np.meshgrid(centers(h, ROWS), centers(w, COLS), indexing="ij")
    d = np.arange(-radius, radius + 1)
    samples = pixels[y.ravel()[:, None, None] + d[:, None], x.ravel()[:, None, None] + d]
    return np.median(samples, axis=(1, 2))[np.argsort(order)]


def film_tag(note):
    film = saturation = None
    developed_dr = auto_dr = None
    if not isinstance(note, bytes) or not note.startswith(b"FUJIFILM") or len(note) < 14:
        raise ValueError("缺少富士 MakerNote，请使用机身返回的原始 JPEG。")
    pos, = struct.unpack_from("<I", note, 8)
    if 12 <= pos <= len(note) - 2:
        count, = struct.unpack_from("<H", note, pos)
        for off in range(pos + 2, min(pos + 2 + count * 12, len(note) - 11), 12):
            key, kind, n, value = struct.unpack_from("<HHIH", note, off)
            if kind == 3 and n == 1:
                if key == 0x1401:
                    film = value
                elif key == 0x1003:
                    saturation = value
                elif key == 0x1403:
                    developed_dr = value
                elif key == 0x140B:
                    auto_dr = value
    # 自动 DR 模板可能保留拍摄时的数值。回传 JPEG 显式指定的显影值优先。
    dr = developed_dr if developed_dr in (100, 200, 400) else auto_dr
    if dr in (200, 400):
        raise DynamicRangeMismatch(f"回传照片为 DR{dr}，请使用 DR100。")
    if saturation in MONO_TAGS:
        return MONO_TAGS[saturation]
    if film in COLOR_TAGS:
        return COLOR_TAGS[film]
    raise ValueError("无法识别富士 FilmMode 和 Saturation，请保留原始照片元数据。")


def open_return(source, model):
    """仅对已知的 1 亿像素成片忽略 Pillow 的软告警，保留解码上限及后续尺寸检查。"""
    body = BODIES[model]
    with warnings.catch_warnings():
        if body.gfx:
            warnings.filterwarnings("ignore", rf"Image size \({body.width * body.height} pixels\)",
                                    Image.DecompressionBombWarning)
        return Image.open(source)


def return_film(im, model):
    body = BODIES[model]
    main = im.getexif()
    check_model(model, model_name(str(main.get(272, ""))))
    if im.format != "JPEG" or im.mode not in ("RGB", "L") or im.size != body.size:
        raise ValueError(f"需要 {model} 全尺寸 {body.width} × {body.height} JPEG，收到 {im.size}。")
    exif = main.get_ifd(34665)
    if exif.get(40961) != 1:
        raise ValueError("回传照片未标记为 sRGB，请将显影色彩空间设为 sRGB。")
    film = film_tag(exif.get(37500))
    if im.mode == "L" and (film not in MONO or film == "Sepia"):
        raise ValueError(f"回传 {film} 应为彩色 JPEG。")
    return film


def read_return(data, film, model=XM5.name):
    """设备声称写入成功并不代表实际应用了胶片模式，必须用输出核对。"""
    with open_return(BytesIO(data), model) as im:
        actual = return_film(im, model)
        if actual != film:
            raise ValueError(f"回传 FilmMode / Saturation 为 {actual}，与 {film} 不符。")
        return np.asarray(im if im.mode == "RGB" else im.convert("RGB"))


def write_cube(path, rgb):
    # UTF-8 标题保留中文批次。即使节点完全相同，不同批次也有独立的个人库 ID。
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(f'TITLE "{path.stem}"\n# SuperViewer SDR sRGB to sRGB, red fastest\n'
                     'LUT_3D_SIZE 33\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n')
        np.savetxt(stream, rgb, fmt="%.7f")


def measure(pixels, seed, folder: Path, name, check):
    """仅发布通过真实 RGB16 三线性插值回读的色表，失败保留中间数据。"""
    from app_common.photo_edit.brand_luts import _parse_brand_lut, apply_brand_lut, validate_brand_lut

    reference, order = targets(seed)
    observed = read_cells(pixels, order)
    grid = observed[:NODES]
    controls = observed[NODES + HELD:].reshape(-1, 3, 3)
    gray = np.median(controls, axis=0)
    spread = np.percentile(np.abs(controls - gray), 95)
    np.savez_compressed(folder / "samples.npz", srgb=reference, measured=observed, order=order)
    if np.min(np.diff(gray.mean(axis=1))) < 12 or spread > 6:
        raise ValueError(f"灰阶校验失败（位置偏差 P95 {spread:.1f} 级）。请检查批次、暗角和镜头校正，建议无镜头模板。")
    if np.min(np.ptp(grid, axis=0)) < 110:
        raise ValueError("回传色域或亮度异常，请检查曝光、动态范围和白平衡。")

    dest = folder / (name + ".cube")
    # TITLE 也参与个人库的内容去重。即使两台机身返回相同节点，也应能按机型区分。
    draft = dest.with_suffix(".tmp")
    write_cube(draft, grid / 255)
    data = draft.read_bytes()
    validate_brand_lut(dest.name, data)
    table = _parse_brand_lut(dest.name, data)
    if table["size"] != SIZE:
        raise ValueError("SuperViewer 解析色表尺寸错误。")
    test = reference[NODES:NODES + HELD]
    rendered = apply_brand_lut(np.rint(test[None] * 65535).astype(np.uint16), table)
    residual = np.abs(rendered[0] / 257 - observed[NODES:NODES + HELD])
    median, p95, p99 = np.percentile(residual.max(axis=1), [50, 95, 99])
    metrics = dict(held=HELD, median=float(median), p95=float(p95), p99=float(p99),
                   gray_p95=float(spread), nodes=NODES)
    if median > 4 or p95 > 9 or p99 > 17:
        raise ValueError(f"留出色块误差过高（中位 {median:.2f}，P95 {p95:.2f}，P99 {p99:.2f}）。请检查几何校正和色块对齐。")
    check()
    draft.replace(dest)
    return dest, metrics
