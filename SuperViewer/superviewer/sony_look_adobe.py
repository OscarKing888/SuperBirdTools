"""读取 Adobe Enhance/Denoise 的 ACR v1 缓存，在索尼显影之前还原降噪的感光阵列。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import struct
import xml.etree.ElementTree as ET

import numpy as np

CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
EXIF = "{http://ns.adobe.com/exif/1.0/}"
TIFF = "{http://ns.adobe.com/tiff/1.0/}"
HEADER = struct.Struct("<4sI4sII16sQQ")
RECORD = struct.Struct("<II16sIIIIIIIQ")
UNSUPPORTED = "这套 ACR 不是已验证的单幅 Adobe AI 降噪缓存，请选择 Adobe 导出的成片"


@dataclass(frozen=True)
class Cache:
    xmp: Path
    acr: Path
    digest: bytes
    size: tuple[int, int]
    crop: tuple[int, int, int, int]
    polynomials: tuple
    blend: tuple[float, float]

    def label(self):
        return f"Adobe AI 降噪缓存（{self.blend[0]:.0%} / {self.blend[1]:.0%}）"

    def signature(self):
        """仅记录通过配对校验后、参与降噪像素计算的参数，与同一 XMP 内的调色记录无关。"""
        values = [self.digest.hex(), self.size, self.crop, self.polynomials, self.blend]
        return hashlib.sha256(json.dumps(values, allow_nan=False).encode("ascii")).hexdigest()


def _field(node, key):
    value = node.get(CRS + key, node.findtext(CRS + key))
    if value is None:
        raise ValueError(UNSUPPORTED)
    return value


def _seq(node, name):
    return node.findall(f"{CRS}{name}/{RDF}Seq/{RDF}li")


def _fraction(text):
    try:
        return float(Fraction(str(text).replace(",", "/")))
    except (ValueError, ZeroDivisionError, OverflowError) as exc:
        raise ValueError("Adobe XMP 中的分数无效") from exc


def _box(node, prefix):
    return tuple(int(_field(node, prefix + k)) for k in ("Left", "Top", "Right", "Bottom"))


def sidecars(raw):
    raw = Path(raw)
    matches = {".xmp": [], ".acr": []}
    for path in raw.parent.iterdir():
        suffix = path.suffix.lower()
        if suffix in matches and path.stem.casefold() == raw.stem.casefold() and path.is_file():
            matches[suffix].append(path)
    if any(len(paths) != 1 for paths in matches.values()):
        raise ValueError("请选择同一张 ARW，并在旁边保留唯一的同名 Adobe XMP 和 .acr 降噪缓存")
    return matches[".xmp"][0], matches[".acr"][0]


def _tiff_bounds(cache):
    with cache.acr.open("rb") as stream:
        header = stream.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError(UNSUPPORTED)
        magic, version, kind, count, reserved, identity, length, offset = HEADER.unpack(header)
        size = cache.acr.stat().st_size
        # v1 单记录容器以四字节对齐，长度字段不包括末尾填充。
        if ((magic, version, kind, count, reserved) != (b"ACR\0", 1, b"ARW\0", 1, 0)
                or identity != cache.digest or offset != HEADER.size or (length+3)//4*4 != size-offset):
            raise ValueError("ACR 容器版本或缓存标识与 XMP 不匹配")
        data = stream.read(RECORD.size)
        if len(data) != RECORD.size:
            raise ValueError(UNSUPPORTED)
        tag, ver, key, w, h, planes, pixel, payload, codec, count, zero = RECORD.unpack(data)
        if ((tag, ver, key, w, h, planes, pixel, codec, count, zero) !=
                (5, 2, cache.digest, *cache.size, 3, 3, 2, 1, 0)
                or payload != length-44 or stream.read(4) != b"II*\0"):
            raise ValueError(UNSUPPORTED)
    start = offset + RECORD.size
    return start, length-RECORD.size


def read_cache(raw, pair=None):
    import tifffile
    raw = Path(raw)
    xmp, acr = pair if pair is not None else sidecars(raw)
    if xmp.stat().st_size > 32*1024*1024:
        raise ValueError("Adobe XMP 超过可读取的大小")
    root = ET.parse(xmp).getroot()
    filters = root.findall(f".//{CRS}Filters/{RDF}Seq/{RDF}li/{RDF}Description")
    if (len(filters) != 1 or _field(filters[0], "Name") != "Enhance"
            or "/Denoise=" not in _field(filters[0], "Title")):
        raise ValueError(UNSUPPORTED)
    images = filters[0].findall(f"{CRS}Images/{RDF}Seq/{RDF}li/{RDF}Description")
    if len(images) != 1:
        raise ValueError(UNSUPPORTED)
    im = images[0]
    if (tuple(_field(im, k) for k in ("BlendType", "BlendWhiteBalanceMode", "MatrixTypeA",
                                       "MatrixTypeB", "MatrixTypeC")) != ("1", "2", "1", "1", "4")
            or _fraction(_field(im, "Opacity")) != 1):
        raise ValueError(UNSUPPORTED)
    params = tuple(_fraction(n.text) for n in _seq(im, "BlendParams"))
    variants = _seq(im, "ColorVariations")
    if (len(params) != 4 or params[2:] != (1, 1) or len(variants) != 1
            or not all(0 <= v <= 1 for v in params) or max(params[:2]) <= 0):
        raise ValueError(UNSUPPORTED)
    variation = variants[0]
    black = [_fraction(_field(n, "Black")) for n in _seq(variation, "BlackLevels")]
    poly = tuple(tuple(_fraction(n.text) for n in _seq(ch, "MapPolynomial"))
                 for ch in _seq(variation, "Linearization"))
    groups = _seq(variation, "ImageGroup")
    if black != [0, 0, 0] or len(poly) != 3 or any(len(ch) != 4 for ch in poly) or len(groups) != 1:
        raise ValueError(UNSUPPORTED)
    g = groups[0]
    size = (int(_field(g, "SizeX")), int(_field(g, "SizeY")))
    crop = _box(im, "ReferenceDefaultCropArea")
    left, top, right, bottom = crop
    if (not (0 <= left < right <= size[0] and 0 <= top < bottom <= size[1])
            or _box(im, "ReferenceImageArea") != (0, 0, *size)
            or (right-left, bottom-top) != (int(_field(g, "Stage3X")), int(_field(g, "Stage3Y")))
            or _field(g, "PixelType") != "3" or _field(g, "Planes") != "3"):
        raise ValueError(UNSUPPORTED)
    cache = Cache(xmp, acr, bytes.fromhex(_field(g, "OriginalInstanceDigest")), size, crop, poly, params[:2])
    _tiff_bounds(cache)
    # 缓存和 XMP 由 Adobe 实例标识配对，XMP 和 ARW 再核对机身、拍摄秒与小数秒。
    photo = next((n for n in root.iter(RDF+"Description") if n.get(EXIF+"DateTimeOriginal")), None)
    if photo is None:
        raise ValueError("Adobe XMP 缺少原片拍摄时间，无法确认配对")
    if (photo.get(CRS+"AllowFilters", "1") in ("0", "False", "false")
            or filters[0].get(CRS+"Enabled", "True").lower() in ("false", "0")):
        raise ValueError("这份 XMP 已关闭 Adobe 降噪")
    stamp = datetime.fromisoformat(photo.get(EXIF+"DateTimeOriginal"))
    with tifffile.TiffFile(raw) as tif:
        tags = tif.pages[0].tags
        exif = tags.valueof("ExifTag", {})
        frac = str(exif.get("SubsecTimeOriginal", "")).ljust(6, "0")[:6]
        if (photo.get(TIFF+"Model") != tags.valueof("Model")
                or stamp.strftime("%Y:%m:%d %H:%M:%S") != exif.get("DateTimeOriginal")
                or ("SubsecTimeOriginal" in exif and stamp.microsecond != int(frac))):
            raise ValueError("这套 Adobe 降噪文件属于另一张原片")
    return cache


def _luts(cache):
    x = np.linspace(0, 1, 65536, dtype=np.float32)
    tables = [np.polynomial.polynomial.polyval(x, np.asarray(p, np.float32)) for p in cache.polynomials]
    if any(not np.isfinite(t).all() or t.min() < -.01 or t.max() > 1.02
           or np.any(np.diff(t) < -1e-6) for t in tables):
        raise ValueError("无法解释 ACR 的线性化曲线")
    return tables


def _blend_band(bayer, cache_rgb, layout, tables, amounts):
    import cv2
    # 每个 Bayer 位置只读取对应的缓存通道。用拍摄白平衡分离亮度与色度噪声，
    # 再按 XMP 的两个混合系数传回感光阵列，索尼的白平衡和色彩变换仍在后面执行。
    residuals, block_errors = [], []
    luminance = 0.
    for y, x, c, black, span, gain, weight in layout:
        original = (bayer[y::2, x::2].astype(np.float32)-black)/span
        diff = tables[c][cache_rgb[y::2, x::2, c]] - original
        if min(diff.shape) >= 16:
            h, w = (n//16 for n in diff.shape)
            means = cv2.resize(diff[:h*16, :w*16], (w, h), interpolation=cv2.INTER_AREA)
            block_errors.append(np.abs(means).ravel())
        residuals.append(diff)
        luminance = luminance + diff * (gain*weight)
    luma, chroma = amounts
    for (y, x, _, _, span, gain, _), diff in zip(layout, residuals):
        plane = bayer[y::2, x::2]
        delta = chroma*diff + ((luma-chroma)/gain)*luminance
        plane[:] = np.rint(np.clip(plane + delta*span, 0, 65535)).astype(np.uint16)
    return block_errors


def denoised_mosaic(raw, cache):
    import rawpy
    import tifffile
    import sony_arw_decoder  # 注册固定版本解码器的空间与裁切模块
    import decoder_params

    with rawpy.imread(str(raw)) as sensor:
        mosaic = sensor.raw_image_visible.copy()
        colors = sensor.color_desc.decode("ascii")
        sizes = sensor.sizes
        pattern = [[sensor.raw_color(sizes.top_margin+y, sizes.left_margin+x) for x in (0, 1)] for y in (0, 1)]
        if sorted(colors[i] for row in pattern for i in row) != list("BGGR"):
            raise ValueError("ACR 降噪仅支持已验证的 RGB Bayer 阵列")
        black = sensor.black_level_per_channel
        white = sensor.white_level
        wb = sensor.camera_whitebalance
    rx, ry, rr, rb = decoder_params.crop_rect(raw)
    x, y, right, bottom = cache.crop
    dx, dy = rx-x, ry-y
    w, h = cache.size
    if ((rr-rx, rb-ry) != (right-x, bottom-y) or min(dx, dy) < 0
            or dx+w > mosaic.shape[1] or dy+h > mosaic.shape[0] or (w | h) & 1):
        raise ValueError("ACR 缓存与索尼 RAW 的传感器画幅不一致")
    layout = []
    green_gain = wb[next(i for row in pattern for i in row if colors[i] == "G")]
    for yy in range(2):
        for xx in range(2):
            i = pattern[(dy+yy)%2][(dx+xx)%2]
            c = "RGB".index(colors[i])
            if not (white > black[i] and green_gain > 0 and wb[i] > 0):
                raise ValueError("无法读取这张 RAW 的传感器范围或白平衡")
            layout.append((yy, xx, c, black[i], white-black[i], wb[i]/green_gain, (.2126,.7152/2,.0722)[c]))
    offset, size = _tiff_bounds(cache)
    with tifffile.TiffFile(cache.acr, offset=offset, size=size) as tif:
        p = tif.pages[0]
        if (len(tif.pages) != 1 or p.shape != (h, w, 3) or p.dtype != np.uint16
                or p.photometric != 2 or p.compression != 52546):
            raise ValueError(UNSUPPORTED)
        rgb = p.asarray(maxworkers=4)
    tables, errors = _luts(cache), []
    for row in range(0, h, 256):
        end = min(h, row+256)
        errors.extend(_blend_band(mosaic[dy+row:dy+end, dx:dx+w], rgb[row:end], layout, tables, cache.blend))
    if not errors or np.percentile(np.concatenate(errors), 95) > .025:
        raise ValueError("ACR 的感光像素与原始 ARW 不匹配，请核对拍摄和裁切")
    return mosaic
