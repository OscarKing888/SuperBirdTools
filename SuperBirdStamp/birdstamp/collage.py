"""拼图的无窗口布局、渲染与原子导出；GUI 和 CLI 使用同一入口。"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import tempfile
from typing import Callable, Sequence

from PIL import Image, ImageColor, ImageOps

from app_common.image_formats import RAW_EXTENSIONS
from birdstamp.export_workers import run_export_tasks
from birdstamp.export_stage.sequence_export_workers import resolve_sequence_export_workers

PRESETS = {
    'vertical': ('纵向长图', 1, 0),
    'horizontal': ('横向拼图', 0, 1),
    'grid4': ('4 宫格 · 2 × 2', 2, 2),
    'grid6': ('6 宫格 · 3 × 2', 3, 2),
    'grid9': ('9 宫格 · 3 × 3', 3, 3),
    'grid16': ('16 宫格 · 4 × 4', 4, 4),
    'custom': ('自定义宫格', 0, 0),
}
MAX_IMAGES = 64
MAX_PIXELS = 64_000_000
MAX_EDGE = 32768


class CollageCancelled(Exception):
    """用户取消；不发布不完整的输出。"""


@dataclass(frozen=True)
class CollageOptions:
    preset: str = 'vertical'
    # 仅兼容旧工作区/CLI；新拼图由最终画布自动计算单格。
    cell_size: int | None = None
    gap: int = 12
    margin: int = 12
    background: str = '#FFFFFF'
    fit: str = 'contain'
    width: int = 1080
    height: int = 1440
    columns: int = 2
    rows: int = 2

    def __post_init__(self):
        if self.preset not in PRESETS:
            raise ValueError('请选择有效的拼图排版')
        for name, low, high in (('cell_size', 64, 4096), ('gap', 0, 256), ('margin', 0, 256),
                                ('width', 1, MAX_EDGE), ('height', 1, MAX_EDGE),
                                ('columns', 1, MAX_IMAGES), ('rows', 1, MAX_IMAGES)):
            value = getattr(self, name)
            if name == 'cell_size' and value is None:
                continue
            if not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f'{name} 必须在 {low}–{high} 之间')
        if self.fit not in ('contain', 'cover'):
            raise ValueError('请选择完整显示或居中裁满')
        ImageColor.getrgb(self.background)


@dataclass(frozen=True)
class CollagePlan:
    size: tuple[int, int]
    boxes: tuple[tuple[int, int, int, int], ...]


def _grid_dimensions(options: CollageOptions) -> tuple[int, int]:
    if options.preset == 'custom':
        if options.columns * options.rows > MAX_IMAGES:
            raise ValueError(f'自定义宫格最多 {MAX_IMAGES} 格，请减小横向列数或纵向行数')
        return options.columns, options.rows
    return PRESETS[options.preset][1:]


def plan_collage(sizes: Sequence[tuple[int, int]], options: CollageOptions) -> CollagePlan:
    count = len(sizes)
    if not 1 <= count <= MAX_IMAGES:
        raise ValueError(f'请添加 1–{MAX_IMAGES} 张照片')
    if any(w <= 0 or h <= 0 for w, h in sizes):
        raise ValueError('照片尺寸无效')
    cols, rows = _grid_dimensions(options)
    if cols and rows and count > cols * rows:
        raise ValueError(f'此排版最多容纳 {cols * rows} 张，当前有 {count} 张；请移除多余照片或更换排版')
    side, gap, margin = options.cell_size, options.gap, options.margin
    boxes = []
    if side is None:
        size = (options.width, options.height)
        _check_canvas_size(size)
        # 长条按原片比例分配长度；宫格均分，累计边界吸收舍入余数。
        if options.preset == 'vertical':
            xs = _cell_spans(size[0], [1], gap, margin)
            ys = _cell_spans(size[1], [h / w for w, h in sizes], gap, margin)
            cols = 1
        elif options.preset == 'horizontal':
            xs = _cell_spans(size[0], [w / h for w, h in sizes], gap, margin)
            ys = _cell_spans(size[1], [1], gap, margin)
            cols = count
        else:
            xs = _cell_spans(size[0], [1] * cols, gap, margin)
            ys = _cell_spans(size[1], [1] * rows, gap, margin)
        for index in range(count):
            x, right = xs[index % cols]
            y, bottom = ys[index // cols]
            boxes.append((x, y, right, bottom))
    elif options.preset in ('vertical', 'horizontal'):
        vertical = options.preset == 'vertical'
        offset = margin
        for width, height in sizes:
            w, h = (side, max(1, round(side * height / width))) if vertical else (max(1, round(side * width / height)), side)
            x, y = (margin, offset) if vertical else (offset, margin)
            boxes.append((x, y, x + w, y + h))
            offset += (h if vertical else w) + gap
        size = (side + 2 * margin, offset - gap + margin) if vertical else (offset - gap + margin, side + 2 * margin)
    else:
        size = (cols * side + (cols - 1) * gap + 2 * margin, rows * side + (rows - 1) * gap + 2 * margin)
        for index in range(count):
            x = margin + (index % cols) * (side + gap)
            y = margin + (index // cols) * (side + gap)
            boxes.append((x, y, x + side, y + side))
    _check_canvas_size(size)
    return CollagePlan(size, tuple(boxes))


def _check_canvas_size(size):
    if max(size) > MAX_EDGE or size[0] * size[1] > MAX_PIXELS:
        raise ValueError('拼图过大（最多 6400 万像素，单边 32768 px），请减小分辨率')


def _cell_spans(length, weights, gap, margin):
    available = length - 2 * margin - (len(weights) - 1) * gap
    if available < len(weights):
        raise ValueError('画布空间不足，请减小间距、外边距或增大分辨率')
    total, accumulated, previous = sum(weights), 0, 0
    spans = []
    for index, weight in enumerate(weights):
        accumulated += weight
        # 极端长宽比也至少分到 1 px，且不挤掉后续照片。
        end = min(available - (len(weights) - index - 1),
                  max(previous + 1, round(available * accumulated / total)))
        offset = margin + index * gap
        spans.append((offset + previous, offset + end))
        previous = end
    return spans


def _check_cancel(cancel):
    if cancel():
        raise CollageCancelled()


def collage_signature(paths, options):
    """顺序、来源或版式变化都会使上次拼图失效。"""
    def stamp(path):
        path = Path(path).resolve()
        stat = path.stat()
        return path, stat.st_size, stat.st_mtime_ns

    return options, tuple(stamp(path) for path in paths)


@dataclass(frozen=True)
class CollagePreview:
    signature: tuple
    overlays: dict | None
    image: Image.Image


def _source_properties(path):
    from birdstamp.decoders.image_decoder import read_decoded_image_size

    path = Path(path)
    size = read_decoded_image_size(path)
    if path.suffix.lower() in RAW_EXTENSIONS:
        return size, False
    # 仅查看文件头，不再为每张素材解码一张 64 px 的探测图。
    with Image.open(path) as image:
        return size, 'A' in image.getbands() or 'transparency' in image.info


def render_collage(paths: Sequence[Path], options: CollageOptions, *, preview_edge: int | None = None,
                   cancel: Callable[[], bool] = lambda: False,
                   progress: Callable[[int, int], None] = lambda done, total: None):
    """素材有界并行解码，协调线程合成。原生尺寸的预览与成片使用同一采样。"""
    from birdstamp.decoders.image_decoder import decode_image, decode_image_for_preview
    if not 1 <= len(paths) <= MAX_IMAGES:
        raise ValueError(f'请添加 1–{MAX_IMAGES} 张照片')
    cols, rows = _grid_dimensions(options)
    if cols and rows and len(paths) > cols * rows:
        plan_collage([(1, 1)] * len(paths), options)
    sizes, alpha_flags = [], []
    for path in paths:
        _check_cancel(cancel)
        source_size, alpha = _source_properties(path)
        sizes.append(source_size)
        alpha_flags.append(alpha)
    plan = plan_collage(sizes, options)
    scale = min(1.0, max(1, preview_edge) / max(plan.size)) if preview_edge is not None else 1.0
    size = tuple(max(1, round(v * scale)) for v in plan.size)
    canvas = Image.new('RGB', size, options.background)
    def prepare(index):
        _check_cancel(cancel)
        path, source_size = paths[index], sizes[index]
        x, y, right, bottom = (round(v * scale) for v in plan.boxes[index])
        target = (max(1, right - x), max(1, bottom - y))
        limit = None
        if scale < 1:
            factor = max(target[0] / source_size[0], target[1] / source_size[1])
            limit = min(4096, max(64, math.ceil(max(source_size) * factor)))
        if alpha_flags[index]:
            # 照片解码器统一输出 RGB，拼图素材需将透明区留给用户选择的背景。
            with Image.open(path) as original:
                if limit is not None:
                    original.thumbnail((limit, limit), Image.Resampling.LANCZOS)
                ImageOps.exif_transpose(original, in_place=True)
                source = original.convert('RGBA')
        elif limit is None:
            source = decode_image(Path(path))
        else:
            source = decode_image_for_preview(Path(path), max_long_edge=limit)
        try:
            _check_cancel(cancel)
            method = ImageOps.fit if options.fit == 'cover' and (options.cell_size is None or (cols and rows)) else ImageOps.contain
            tile = method(source, target, method=Image.Resampling.LANCZOS)
            return tile, (x + (target[0] - tile.width) // 2, y + (target[1] - tile.height) // 2)
        finally:
            source.close()

    def paste(index, result):
        tile, position = result
        try:
            if 'A' in tile.getbands():
                with tile.getchannel('A') as alpha:
                    canvas.paste(tile, position, alpha)
            else:
                canvas.paste(tile, position)
        finally:
            tile.close()
        progress(index + 1, len(paths))

    try:
        pixels = max(max(w * h for w, h in sizes),
                     max((r - x) * (b - y) for x, y, r, b in plan.boxes))
        workers = resolve_sequence_export_workers(0, len(paths), max_frame_pixels=pixels)
        run_export_tasks(range(len(paths)), prepare, workers=workers, ordered=True,
                         check_cancel=lambda: _check_cancel(cancel), completed=paste,
                         discard=lambda result: result[0].close())
        _check_cancel(cancel)
        return canvas, plan
    except BaseException:
        canvas.close()
        raise


def export_collage(paths: Sequence[Path], options: CollageOptions, output: Path, *, overlays=None,
                   preview: CollagePreview | None = None,
                   cancel=lambda: False, progress=lambda done, total: None) -> Path:
    """同目录暂存后替换目标，失败/取消保留已有文件，禁止覆盖任何输入照片。"""
    output = Path(output)
    if output.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
        raise ValueError('拼图支持导出 PNG 或 JPEG')
    for path in paths:
        if output.resolve() == Path(path).resolve() or (output.exists() and os.path.samefile(path, output)):
            raise ValueError('不能将拼图覆盖到输入照片，请另选输出文件')
    _check_cancel(cancel)
    signature = collage_signature(paths, options)
    total = len(paths) + 2  # 素材、叠加层、最终编码与发布。
    reused = (preview is not None and preview.signature == signature and preview.overlays == overlays
              and options.cell_size is None and preview.image.size == (options.width, options.height))
    if reused:
        result = preview.image
    else:
        result, _ = render_collage(paths, options, cancel=cancel,
                                   progress=lambda done, _: progress(done, total))
    temporary = None
    try:
        _check_cancel(cancel)
        if not reused and overlays:
            from birdstamp.overlays.render import build_scene, compose_scene
            scene = build_scene(overlays, result.size)
            try:
                composed = compose_scene(result, scene)
            finally:
                scene.close()
            result.close()
            result = composed
        progress(total - 1, total)
        _check_cancel(cancel)
        with tempfile.NamedTemporaryFile(prefix='.birdstamp-collage-', suffix=output.suffix,
                                         dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
        if output.suffix.lower() in ('.jpg', '.jpeg'):
            with result.convert('RGB') as rgb:
                rgb.save(temporary, format='JPEG', quality=95, subsampling=0)
        else:
            result.save(temporary, format='PNG')
        _check_cancel(cancel)
        if signature != collage_signature(paths, options):
            raise RuntimeError('导出期间拼图素材发生变化，请重新导出')
        os.replace(temporary, output)
        progress(total, total)
        return output
    finally:
        if not reused:
            result.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)
