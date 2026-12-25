"""只处理支持机型的未压缩、无裁切 RAF。始终在副本中替换感光数据。"""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import struct

import numpy as np

from .chart import COLS, ROWS, read_cells, targets
from .models import BODIES, Body
from .preview import replace_previews

# GFX 的单个未压缩感光区就有 206,734,464 字节。
MAX_RAF = 224 << 20


def _records(data):
    offset, length, base, total = struct.unpack_from(">4I", data, 92)
    if not (148 <= offset < offset + length <= base < base + total <= len(data)):
        raise ValueError("RAF 数据区越界或文件不完整。")
    records = memoryview(data)[offset:offset + length]
    count, = struct.unpack_from(">I", records)
    pos = 4
    meta = {}
    if count > 512:
        raise ValueError("RAF 记录数异常。")
    for _ in range(count):
        tag, size = struct.unpack_from(">HH", records, pos)
        pos += 4
        meta[tag] = records[pos:pos + size]
        pos += size
    if pos > length:
        raise ValueError("RAF 记录被截断。")
    return meta, base, memoryview(data)[base:base + total]


def _tags(tiff):
    def directory(offset):
        size, = struct.unpack_from("<H", tiff, offset)
        if size > 512:
            raise ValueError("RAF 目录过大。")
        for i in range(size):
            yield struct.unpack_from("<HHII", tiff, offset + 2 + i * 12)

    if tiff[:4] != b"II*\0":
        raise ValueError("不支持此 RAF 的数据布局。")
    first, = struct.unpack_from("<I", tiff, 4)
    sub = next(v for k, typ, n, v in directory(first) if (k, typ, n) in (
        (0xF000, 13, 1), (0xF000, 4, 1)))
    out, corrections = {}, []
    for tag, kind, count, value in directory(sub):
        # 支持的机型均以九个节点记录镜头校正曲线。保留节点位置与分母。
        if tag in (0xF00B, 0xF00F, 0xF010):
            if (kind != 10 or count != (29 if tag == 0xF00F else 19)
                    or value < sub + 2 + 12 * struct.unpack_from("<H", tiff, sub)[0]):
                raise ValueError("无法识别镜头校正表，请改用无镜头模板。")
            stop = 28 if tag == 0xF00F else 19
            for i in range(10, stop):
                offset = value + 8 * i
                _, denom = struct.unpack_from("<ii", tiff, offset)
                neutral = denom * 100 if tag == 0xF010 else 0
                if denom <= 0 or neutral >= 2**31:
                    raise ValueError("镜头校正表的分母无效。")
                corrections.append((offset, neutral))
            continue
        if kind != 4 or not 1 <= count <= 36:
            continue
        out[tag] = (value,) if count == 1 else struct.unpack_from(f"<{count}I", tiff, value)
    return out, corrections


@dataclass(frozen=True)
class Layout:
    body: Body
    bits: int
    corrections: tuple
    top: int
    left: int
    start: int
    pattern: np.ndarray
    black: np.ndarray
    gains: np.ndarray

    def strip(self, data):
        return np.ndarray((self.body.raw_height, self.body.raw_width), dtype="<u2", buffer=data, offset=self.start)

    def paint(self, data, colors):
        """色阵相位以整片左上为原点。分行写入，避免同时展开全图浮点 RGB。"""
        sensor = self.strip(data)
        rows, cols, _ = colors.shape
        xs = np.clip((np.arange(self.body.raw_width) - self.left) * cols // self.body.width, 0, cols - 1)
        ys = np.clip((np.arange(self.body.raw_height) - self.top) * rows // self.body.height, 0, rows - 1)
        period = len(self.pattern)
        columns = np.arange(self.body.raw_width) % period
        white = (1 << self.bits) - 1
        for y in range(period):
            row = sensor[y::period]
            index = self.pattern[y, columns]
            black = self.black[y, columns]
            scale = (white - black) / self.gains[index]
            for i in range(0, len(row), 64):
                values = colors[ys[y::period][i:i + 64, None], xs, index]
                row[i:i + 64] = np.rint(np.clip(black + scale * values, black, white))


def parse(data):
    if not 148 <= len(data) <= MAX_RAF or data[:16] != b"FUJIFILMCCD-RAW ":
        raise ValueError("请选择原始富士 RAF 文件。")
    body = BODIES.get(data[28:60].rstrip(b" \0").decode("ascii", "replace"))
    if body is None:
        raise ValueError(f"只接受以下机型的 RAF 模板（{'、'.join(BODIES)}）。")
    try:
        meta, base, tiff = _records(data)
        tags, corrections = _tags(tiff)
        top, left = struct.unpack(">HH", meta[0x110])
        h, w = struct.unpack(">HH", meta[0x111])
        if ((w, h) != body.size or left + w > body.raw_width or top + h > body.raw_height
                or struct.unpack(">HH", meta[0x115]) != body.aspect[::-1]):
            raise ValueError(f"请用无裁切的横向 {body.ratio}、L 尺寸模板。")
        start, = tags[0xF007]
        length, = tags[0xF008]
        bits, = tags[0xF003]
        if ((tags[0xF001], tags[0xF002]) != ((body.raw_width,), (body.raw_height,)) or bits not in body.depths
                or tags.get(0xF005, (0,)) not in ((0,), (body.raw_width // 2,))
                or start < 1024 or start + length > len(tiff) or length != body.raw_width * body.raw_height * 2
                or any(offset + 8 > start for offset, _ in corrections)):
            raise ValueError(f"需要{body.template_hint}，请关闭压缩、无损压缩及裁切。")
        if body.gfx:
            # 两款 GFX 的 RAF 不含 X-Trans 记录。全感光区为 RGGB，两个绿色共用白平衡。
            if meta[0x130] != bytes((10, 11, 9, 8)) or 0x131 in meta:
                raise ValueError("GFX Bayer 色阵无效。")
            cfa = np.array([[0, 1], [1, 2]], dtype=np.uint8)
        else:
            cfa = np.frombuffer(meta[0x131], np.uint8)[::-1].reshape(6, 6)
            if np.bincount(cfa.ravel()).tolist() != [8, 20, 8]:
                raise ValueError("X-Trans 色阵无效。")
        black = np.array(tags[0xF00A]).reshape(cfa.shape)
        g, r, b = tags[0xF00E][:3]
        if not g or black.max() >= 1 << (bits - 2) or not (.5 <= r/g <= 5 and .5 <= b/g <= 5):
            raise ValueError("黑电平或白平衡无效，请使用日光白平衡。")
        return Layout(body, bits, tuple((base + i, v) for i, v in corrections),
                      top, left, base + start, cfa.copy(), black, np.array([r/g, 1., b/g]))
    except (KeyError, StopIteration, struct.error) as exc:
        raise ValueError("RAF 缺失必要的感光数据或目录损坏。") from exc


def _linear(data, layout):
    """与 Viewer 默认 RAW 解码相同的相机白平衡、线性 sRGB 输出和禁用自动增亮。"""
    import rawpy
    with rawpy.imread(BytesIO(data)) as raw:
        s = raw.sizes
        if s.flip != 0:
            raise ValueError("请使用横向正立的 RAF 模板。")
        # LibRaw 将 RGGB 的第二个绿色编号为 3。
        pattern = raw.raw_pattern
        if layout.body.gfx:
            pattern = np.where(pattern == 3, 1, pattern)
        if (not np.array_equal(pattern, layout.pattern)
                or not np.array_equal(raw.raw_image, layout.strip(data))):
            raise ValueError("LibRaw 复核感光数据失败，已停止。")
        rgb = raw.postprocess(use_camera_wb=True, use_auto_wb=False, no_auto_bright=True,
                              output_bps=16, gamma=(1, 1), output_color=rawpy.ColorSpace.sRGB)
        y, x = layout.top - s.top_margin, layout.left - s.left_margin
        width, height = layout.body.size
        image = rgb[y:y + height, x:x + width]
        if image.shape != (height, width, 3):
            raise ValueError(f"LibRaw 可见区域与 {layout.body.name} 画幅不符。")
        return image


def build_chart(template, seed, progress):
    """用离线探针测出当前 LibRaw 的线性变换，再逆映射 Viewer 的 sRGB 网格。"""
    from app_common.image_pixels import linear_to_srgb

    layout = parse(template)
    data = bytearray(template)
    # 色块由数值生成，无真实镜头。只中和副本的畸变、色差与暗角曲线。
    for offset, neutral in layout.corrections:
        struct.pack_into("<i", data, offset, neutral)
    progress(12, f"校准 {layout.body.name} 感光数据与 SuperViewer 的线性 sRGB 转换")
    # 使用中灰附近的色块以避开负数和高光裁切。首块白场固定自动白点范围。
    probes = np.array(np.meshgrid(*([[.23, .33, .43]] * 3))).reshape(3, -1).T
    panel = np.vstack((np.ones(3), probes)).reshape(4, 7, 3)
    layout.paint(data, panel)
    linear = _linear(data, layout)
    h, w = linear.shape[:2]
    values = linear[h // 8::h // 4, w // 14::w // 7].reshape(-1, 3)[1:] / 65535.
    matrix = np.linalg.lstsq(probes, values, rcond=None)[0]
    del linear
    if np.linalg.cond(matrix) > 12 or np.max(np.abs(probes @ matrix - values)) > .005:
        raise ValueError("线性 sRGB 探针未通过，请更新 rawpy 并检查模板。")

    progress(28, "生成 35,937 个网格色块、1,800 个留出色块和 663 个灰阶检查点")
    rgb, order = targets(seed)
    linear = np.where(rgb < .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
    camera = linear @ np.linalg.inv(matrix)
    layout.paint(data, camera[order].reshape(ROWS, COLS, 3))

    progress(36, "生成本批色卡的内嵌预览和缩略图")
    try:
        replace_previews(data, seed, layout.body)
    except (ValueError, struct.error) as exc:
        # 兼容旧模板。无法确定偏移时保留原预览，仍须完整复核感光区。
        progress(37, f"已保留模板原预览，请注意分享时的隐私。{exc}")
    layout = parse(data)
    progress(40, "用 LibRaw 重新显影并核对色块输入")
    actual = linear_to_srgb(read_cells(_linear(data, layout), order) / 65535.)
    delta = np.max(np.abs(actual - rgb), axis=-1) * 255
    p95, p99 = np.percentile(delta, (95, 99))
    if p95 > 3 or p99 > 6 or delta.max() > 16:
        raise ValueError(f"输入色块与显影结果不匹配（P95 {p95:.2f}，最大 {delta.max():.2f} 级）。")
    return data, dict(lens_terms=len(layout.corrections), matrix=matrix.tolist(), p95=float(p95), p99=float(p99),
                      maximum=float(delta.max()), wb=layout.gains.tolist())
