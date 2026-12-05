"""从同一曝光的原始 ARW 和外部显影估计颜色映射，保留外部成片的真实像素细节。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path

import cv2
import numpy as np

GRID = 25
BLOCK = 32
MAX_ERROR = .05
EXTERNAL_TYPES = (".png", ".tif", ".tiff", ".dng")


def _blocks(rgb):
    height, width = rgb.shape[:2]
    h, w = height // BLOCK, width // BLOCK
    if min(h, w) < 6:
        raise ValueError("图像太小，不能验证外观颜色")
    return cv2.resize(rgb[:h*BLOCK, :w*BLOCK], (w, h),
                      interpolation=cv2.INTER_AREA).astype(np.float32)


def _check_geometry(a, b):
    # 局部亮度梯度可跨色调曲线比较，识别裁切、旋转和错帧。
    def gradients(rgb):
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        return np.stack([cv2.Sobel(gray, cv2.CV_32F, x, 1-x) for x in (0, 1)], axis=-1)
    aa, bb = gradients(a), gradients(b)
    strengths = np.linalg.norm(aa, axis=-1) * np.linalg.norm(bb, axis=-1)
    mask = strengths > max(.0001, np.percentile(strengths, 65))
    cosine = (aa * bb).sum(-1) / np.maximum(strengths, 1e-8)
    if mask.sum() < 20 or np.mean(cosine[mask]) < .72:
        raise ValueError("降噪成片与原始 ARW 的画面没有对齐。请选择同一曝光、相同裁切和方向的文件。")


def _basis(rgb):
    r, g, b = rgb.T
    return np.column_stack((np.ones_like(r), r, g, b, r*r, g*g, b*b, r*g, r*b, g*b))


def _corners(rgb):
    coordinates = np.clip(rgb, 0, 1) * (GRID - 1)
    lower = np.minimum(coordinates.astype(np.int32), GRID-2)
    frac = coordinates - lower
    base = (lower[:, 0] * GRID + lower[:, 1]) * GRID + lower[:, 2]
    for r in (0, 1):
        for g in (0, 1):
            for b in (0, 1):
                weight = ((frac[:, 0] if r else 1-frac[:, 0]) *
                          (frac[:, 1] if g else 1-frac[:, 1]) *
                          (frac[:, 2] if b else 1-frac[:, 2]))
                yield base + r*GRID*GRID + g*GRID + b, weight


def _grid(source, target):
    # 二次曲面负责稀疏颜色区域；三线性网格拟合局部差异。
    design = _basis(source)
    regularizer = np.eye(design.shape[1]) * .01
    coefficients = np.linalg.solve(design.T @ design + regularizer, design.T @ target)
    axis = np.linspace(0, 1, GRID, dtype=np.float32)
    nodes = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
    table = _basis(nodes) @ coefficients
    residual = target - design @ coefficients
    counts = np.zeros(len(nodes))
    sums = np.zeros((len(nodes), 3))
    for index, weight in _corners(source):
        counts += np.bincount(index, weights=weight, minlength=len(nodes))
        for c in range(3):
            sums[:, c] += np.bincount(index, weights=weight * residual[:, c], minlength=len(nodes))
    return np.ascontiguousarray(table + sums / (counts[:, None]+.2), dtype=np.float32)


def _map(rgb, table):
    samples = np.reshape(rgb, (-1, 3))
    output = np.zeros(samples.shape, dtype=np.float32)
    for index, weight in _corners(samples):
        output += table[index] * weight[:, None]
    return np.clip(output.reshape(rgb.shape), 0, 1)


def transfer(source, target):
    if source.shape != target.shape:
        raise ValueError("降噪成片与机内画幅尺寸不同，请导出原始尺寸并保留拍摄方向")
    small, goal = _blocks(source), _blocks(target) / 65535
    _check_geometry(small, goal)
    yy, xx = np.indices(goal.shape[:2])
    # 整片保留相邻 8×8 个测量块作交叉验证，避免同一区域同时参与拟合和验收。
    holdout = (xx//8 + 3*(yy//8)) % 5 == 0
    if not np.any(holdout) or np.count_nonzero(~holdout) < 10:
        raise ValueError("图像过小，无法留出独立区域验证颜色")
    table = _grid(small[~holdout], goal[~holdout])
    result = np.empty(target.shape, dtype=np.uint16)
    # 拟合和验收使用整幅图。逐点查表没有邻域依赖，各线程直接写不重叠的行。
    rows = max(1, min(48, 280_000 // source.shape[1]))
    bands = range(0, len(source), rows)
    def apply_band(y):
        band = slice(y, y + rows)
        result[band] = np.rint(65535 * _map(source[band], table)).astype(np.uint16)

    workers = min(6, os.cpu_count() or 1, len(bands))
    if workers == 1 or source.shape[0] * source.shape[1] < 1_000_000:
        for y in bands:
            apply_band(y)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(apply_band, bands))
    errors = np.abs(_blocks(result)/65535-goal)
    mean, held = float(errors.mean()), float(errors[holdout].mean())
    if max(mean, held) > MAX_ERROR:
        raise ValueError(f"这张成片的颜色超出 5% 目标（全图 {mean:.2%}，留出区域 {held:.2%}），请改用原始 ARW")
    return result, f"与同一张 RAW 目标显影的平均 RGB 差 {mean:.2%}，留出区域 {held:.2%}"


def _check_capture(raw, processed):
    import json
    from app_common.exif_io import get_exiftool_executable_path
    from app_common.exif_io.exiftool_runner import run_exiftool_utf8_args

    # 外部软件可能清空 EXIF；有拍摄时间时可发现相同构图下的不同曝光。
    args = ["-j", "-api", "structformat=jsonq", "-DateTimeOriginal", "-SubSecTimeOriginal", "-SerialNumber", str(raw), str(processed)]
    executable = get_exiftool_executable_path()
    if not executable:
        raise RuntimeError("缺少 ExifTool，无法核对照片来源")
    result = run_exiftool_utf8_args(executable, args, capture_output=True, timeout=40)
    if result.returncode != 0:
        raise ValueError("无法核对原片和外部成片的拍摄元数据")
    a, b = json.loads(result.stdout)
    for tag in ("DateTimeOriginal", "SubSecTimeOriginal", "SerialNumber"):
        if tag not in a or tag not in b:
            continue
        first, second = str(a[tag]), str(b[tag])
        if tag == "SubSecTimeOriginal":
            first, second = first.rstrip("0"), second.rstrip("0")
        if first != second:
            raise ValueError("拍摄元数据表明外部成片来自另一张照片，请重新选择同一曝光的原始 ARW")


def apply_paired_look(external, target, raw):
    from app_common.image_pixels import decode_image
    path = Path(external)
    if path.suffix.lower() not in EXTERNAL_TYPES:
        raise ValueError("请选择已显影的 PNG、TIFF 或降噪 DNG")
    _check_capture(raw, path)
    decoded = decode_image(path)
    if decoded.alpha is not None and np.any(decoded.alpha < 1):
        raise ValueError("请导出保留整幅画面的不透明图像")
    return transfer(decoded.rgb, target)
