"""从本机 A1M2 配置构建当前白平衡下的 sRGB 校色表。近似显影，不启动 Adobe 软件。"""
from __future__ import annotations

import hashlib
import itertools
import os
from pathlib import Path
import string
import struct
import sys
from xml.etree import ElementTree
import zlib

import numpy as np

PROFILE_KEY = "profile-adobe-color-1m2"
PROFILE_LABEL = "本机 Adobe Color（近似）"
# 校色算法随版本演进，命令行复用旧工作目录时也必须重建基础色彩端点。
PROFILE_REVISION = 1
MODEL = "ILCE-1M2"
_DCP_HASH = "13e25dfe06eb368fcdfe2be0e5c5f38cc2a32d6ebde35b08c326aa97a67c0b77"
_TABLE_HASH = "96d27e3a2028442d30595fe3a8fad28d9b6948a9e92deec55b3d7fc4a56ddf97"
_CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
_DIGITS = string.digits + string.ascii_letters + ".-:+=^!/*?`'|()[]{}@%$#"
_SRGB_D65 = np.array([[.4124564, .3575761, .1804375], [.2126729, .7151522, .0721750],
                      [.0193339, .1191920, .9503041]])
_SRGB_D50 = np.array([[.4360747, .3850649, .1430804], [.2225045, .7168786, .0606169],
                      [.0139322, .0971045, .7141733]])
_RIMM_D50 = np.array([[.7976749, .1351917, .0313534], [.2880402, .7118741, .0000857], [0, 0, .82521]])


def profile_paths():
    if sys.platform == "darwin":
        parent = Path("/Library/Application Support")
    elif sys.platform == "win32" and os.environ.get("PROGRAMDATA"):
        parent = Path(os.environ["PROGRAMDATA"])
    else:
        raise ValueError("此系统未找到 Camera Raw 配置目录")
    root = parent / "Adobe" / "CameraRaw"
    return (root / "CameraProfiles/Adobe Standard/Sony ILCE-1M2 Adobe Standard v2.dcp",
            root / "Settings/Adobe/Profiles/Adobe Raw/Adobe Color.xmp")


def _read_pair(paths):
    # 只接受验证过的双光源矩阵和显示表。XMP 的本地化文字、换行不参与匹配。
    dcp, xmp = paths
    with dcp.open("rb") as stream:
        data = stream.read(200_000)
    if hashlib.sha256(data).hexdigest() != _DCP_HASH:
        raise ValueError("这版 Adobe Standard v2 相机配置尚未验证")
    with xmp.open("rb") as stream:
        xml = stream.read(256_000)
    try:
        for node in ElementTree.fromstring(xml).iter():
            name = node.get(_CRS + "LookTable")
            if name:
                table = node.get(_CRS + "Table_" + name, "")
                if hashlib.sha256(table.encode()).hexdigest() == _TABLE_HASH:
                    return data, table
    except ElementTree.ParseError:
        pass
    raise ValueError("本机 Adobe Color 色彩表缺失或版本尚未验证")


def available(model):
    if model != MODEL:
        return False
    try:
        _read_pair(profile_paths())
    except (OSError, ValueError, LookupError):
        return False
    return True


def require_standard(mode, look):
    if mode not in ("raw", "denoise") or look != "none":
        raise ValueError("本机 Adobe Color 近似仅支持标准 RAW 显影或仅降噪，请关闭机内外观")


def _look_table(encoded):
    # DNG 大表使用低位在前的 Base85，前四字节是未压缩长度。
    values = np.frombuffer(encoded.encode("ascii"), np.uint8)
    alphabet = np.zeros(256, np.uint32)
    alphabet[np.frombuffer(_DIGITS.encode("ascii"), np.uint8)] = np.arange(85)
    words = alphabet[values.reshape(-1, 5)] @ np.array([85 ** i for i in range(5)], np.uint32)
    data = zlib.decompress(words.astype("<u4").tobytes()[4:])
    if struct.unpack_from("<5I", data) != (0, 1, 36, 16, 16) or data[-4:] != bytes(4):
        raise ValueError("不支持的 Adobe Color 表结构")
    return np.frombuffer(data[20:-4], "<f4").reshape(16, 36, 16, 3)


def _matrices(data, gain):
    # 已核对摘要的 DCP 是无图像的 IIRC 文件，单个小端 IFD，仅取矩阵和 HSV 数组。
    offset = struct.unpack_from("<I", data, 4)[0]
    count = struct.unpack_from("<H", data, offset)[0]
    tags = {}
    for i in range(count):
        tag, fmt, n, pos = struct.unpack_from("<HHII", data, offset + 2 + 12*i)
        if fmt == 10:  # SRATIONAL
            pairs = np.frombuffer(data, "<i4", 2*n, pos).reshape(3, 3, 2)
            tags[tag] = pairs[:, :, 0] / pairs[:, :, 1]
        elif fmt == 11:  # FLOAT
            tags[tag] = np.frombuffer(data, "<f4", n, pos)

    # A1M2 的原照增益换算到标准机身，迭代估算相关色温并在两光源间按倒色温插值。
    if not np.all(np.isfinite(gain) & (gain > 0)):
        raise ValueError("原片缺少有效的原照白平衡")
    neutral = gain[1] / gain / [.9847, 1, .9235]
    weight = .6

    def interpolate(code):
        return (1 - weight) * tags[code] + weight * tags[code + 1]

    for _ in range(5):
        xyz = np.linalg.solve(interpolate(50721), neutral)
        x, y, _ = xyz / xyz.sum()
        n = (x - .332) / (.1858 - y)
        kelvin = 449*n**3 + 3525*n*n + 6823.3*n + 5520.33
        if not np.isfinite(kelvin) or kelvin <= 0:
            raise ValueError("无法估算原照白平衡")
        weight = float(np.clip((1/2856 - 1/kelvin) / (1/2856 - 1/6504), 0, 1))
    return (interpolate(50964), interpolate(50938).reshape(1, 90, 30, 3),
            tags[50982].reshape(16, 36, 8, 3))


def _apply_hsv(rgb, table):
    import cv2

    # HSV 表按 V、H、S 排列。色相首尾相接，亮度/饱和度端点不外推。
    v, h, s = table.shape[:3]
    hsv = cv2.cvtColor(rgb.astype("f").reshape(-1, 1, 3), cv2.COLOR_RGB2HSV).reshape(-1, 3)
    pos = hsv * [h / 360, s - 1, v - 1]
    index = pos.astype(np.int32)
    fraction = pos - index
    result = np.zeros_like(pos)
    for dh, ds, dv in itertools.product(range(2), range(2), range(min(v, 2))):
        weight = np.prod(1 - abs(fraction - (dh, ds, dv)), axis=1)
        hi, si, vi = (index + (dh, ds, dv)).T
        result += weight[:, None] * table[np.minimum(v - 1, vi), hi % h, np.minimum(s - 1, si)]
    hsv[:, 0] = (hsv[:, 0] + result[:, 0]) % 360
    hsv[:, 1:] = np.clip(hsv[:, 1:] * result[:, 1:], 0, 1)
    return cv2.cvtColor(hsv.reshape(-1, 1, 3), cv2.COLOR_HSV2RGB).reshape(-1, 3)


def _linear(x):
    return np.where(x <= .04045, x / 12.92, ((x + .055) / 1.055)**2.4)


def _tone(x):
    from app_common.image_pixels import linear_to_srgb

    # 在 sRGB 上按自制 33 级中性灰卡的测量点插值。独立于照片内容，仅近似默认影调。
    gray = [0, 3, 7, 14, 24, 37, 52, 66.75, 81, 95, 110, 125, 140, 154, 167, 178.75,
            190, 199, 207, 214, 220.5, 226, 232, 236, 239.75, 243, 245, 247, 248, 250, 250.25, 251.75, 252.25]
    return _linear(np.interp(linear_to_srgb(x), np.linspace(0, 1, len(gray)), gray) / 255)


def _cube(camera, forward, tables):
    from app_common.image_pixels import linear_to_srgb

    # 还原 LibRaw 白平衡后的相机通道比例。截断的高光无法从 sRGB 恢复。
    transform = camera @ _SRGB_D65
    transform /= transform.sum(axis=1, keepdims=True)
    grid = _linear(np.linspace(0, 1, 33))
    rgb = np.stack(np.meshgrid(grid, grid, grid, indexing="ij"), axis=-1).reshape(-1, 3)[:, ::-1]
    pixels = np.clip(rgb @ transform.T @ forward.T @ np.linalg.inv(_RIMM_D50).T, 0, 1)
    for table in tables:
        pixels = _apply_hsv(pixels, table)
    # 保留中间通道在两个极值之间的相对位置，避免独立压缩三通道改变颜色。
    low, high = pixels.min(axis=1, keepdims=True), pixels.max(axis=1, keepdims=True)
    base = _tone(low)
    pixels = base + (pixels - low) * ((_tone(high) - base) / np.maximum(high - low, 1e-12))
    output = linear_to_srgb(pixels @ _RIMM_D50.T @ np.linalg.inv(_SRGB_D50).T)
    if not np.isfinite(output).all():
        raise ValueError("机身色彩矩阵无效")
    return {"name": PROFILE_LABEL, "size": 33, "lut": output.ravel().tolist()}


def camera_model(path):
    import tifffile

    with tifffile.TiffFile(path) as raw:
        return raw.pages[0].tags.valueof("Model")


def build_profile(path, paths, *, white_balance=None):
    import rawpy

    if camera_model(path) != MODEL:
        raise ValueError("本机 Adobe Color 近似当前只支持 A1M2 原片")
    dcp, table = _read_pair(paths)
    with Path(path).open("rb") as stream, rawpy.imread(stream) as photo:
        gain = np.array(white_balance if white_balance is not None else photo.camera_whitebalance, float)[:3]
        camera = np.array(photo.rgb_xyz_matrix, float)[:3]
    forward, hue_sat, look = _matrices(dcp, gain)
    return _cube(camera, forward, (hue_sat, look, _look_table(table)))
