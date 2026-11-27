"""在鸟名的字格上排版元数据拼音。输入是场景已经解析并选定字体的两行文字。"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
from itertools import accumulate
import math
import unicodedata

from PIL import Image, ImageFont

from birdstamp.gui.template_context import MISSING_TEMPLATE_TEXT, canonical_meta_field_key
from birdstamp.render.text_effects import apply_text_shadow, normalize_text_effects, styled_text_layer
from .layout import ancestors


def metadata_field_key(item):
    if item.get('type', 'text') != 'text' or item.get('text_mode') == 'literal':
        return ''
    return canonical_meta_field_key(item['text_source']['key'])


@dataclass(frozen=True)
class TextRun:
    key: str
    text: str
    font: ImageFont.FreeTypeFont
    pen: tuple[int, int]  # Pillow 默认文字锚点相对图层左上角的位置，含效果留白。
    effect_scale: float


def _cell_centers(run, layer):
    # 鸟名为单行汉字。使用实际选中字体的前进宽度，描边和阴影不占字距。
    advance = run.font.getlength
    widths = [advance(char + following) - advance(following) for char, following in zip(run.text, run.text[1:])]
    widths.append(advance(run.text[-1]))
    edges = list(accumulate(widths, initial=0.0))
    left = run.pen[0]
    if layer.item['style'] in ('italic', 'bold_italic') and layer.content_box:
        # 现有斜体是图层剪切。用剪切后的字形中心校正整行字格的水平原点。
        ink_left, _, ink_right, _ = layer.content_box
        left = (ink_left + ink_right - edges[-1]) / 2
    return [left + (a + b) / 2 for a, b in zip(edges, edges[1:])], edges


def _aligned_layer(annotation, run, syllables, name_layer, name_run):
    centers, edges = _cell_centers(name_run, name_layer)
    if any(b <= a for a, b in zip(edges, edges[1:])):
        return None
    effects = normalize_text_effects(annotation.item)
    ascent = run.font.getmetrics()[0]
    baseline = run.pen[1] + ascent
    with ExitStack() as cleanup:
        tiles = []
        for syllable in syllables:
            box = run.font.getbbox(syllable)
            tile, origin, ink = styled_text_layer(
                syllable, box, font=run.font, color=annotation.item['color'], style=annotation.item['style'],
                effects=effects, scale=run.effect_scale, return_ink_bounds=True, draw_shadow=False)
            cleanup.callback(tile.close)
            if ink is None:
                return None
            tiles.append((tile, ink, box[1] - origin[1] - ascent))

        widths = [ink[2] - ink[0] for _, ink, _ in tiles]
        # 两端收在鸟名字宽内，中间的长音节可使用相邻字格的空白。
        gap = .07 * min(b - a for a, b in zip(edges, edges[1:]))
        scale = min(1., edges[1] / widths[0], (edges[-1] - edges[-2]) / widths[-1])
        for i in range(1, len(centers)):
            available = centers[i] - centers[i-1] - gap
            scale = min(scale, 2 * available / (widths[i-1] + widths[i]))

        placed = []
        ink_boxes = []
        pad = 0
        top, bottom = 0, annotation.pixels.height
        for center, (tile, ink, baseline_offset) in zip(centers, tiles):
            w, h = max(1, round(tile.width * scale)), max(1, round(tile.height * scale))
            sx, sy = w / tile.width, h / tile.height
            x = round(center - sx * (ink[0] + ink[2]) / 2)
            y = round(baseline + sy * baseline_offset)
            if (w, h) != tile.size:
                tile = tile.resize((w, h), Image.Resampling.LANCZOS)
                cleanup.callback(tile.close)
            placed.append((tile, x, y))
            ink_boxes.append((x + sx*ink[0], y + sy*ink[1], x + sx*ink[2], y + sy*ink[3]))
            pad = max(pad, -x, x + w - name_layer.pixels.width)
            top, bottom = min(top, y), max(bottom, y + h)
        # 左右对称补足拼音自己的阴影，两个图层的中心可直接用于组合和自由定位。
        pixels = Image.new('RGBA', (name_layer.pixels.width + 2*pad, bottom - top))
        for tile, x, y in placed:
            pixels.alpha_composite(tile, (x + pad, y - top))
    pixels = apply_text_shadow(pixels, effects, run.effect_scale * scale)
    ink = (math.floor(min(b[0] for b in ink_boxes)) + pad, math.floor(min(b[1] for b in ink_boxes)) - top,
           math.ceil(max(b[2] for b in ink_boxes)) + pad, math.ceil(max(b[3] for b in ink_boxes)) - top)
    return replace(annotation, pixels=pixels, size=pixels.size, content_box=ink,
                   rotation=name_layer.rotation, pinyin_target=name_layer.item['id'])


def _pair_rank(annotation, name, chains):
    names = chains[name.item['id']]
    for depth, group in enumerate(chains[annotation.item['id']]):
        if group in names:
            if group['direction'] == 'row':
                return None  # 显式并排的两行文字各自占位。
            return (0, depth + names.index(group), math.dist(annotation.center, name.center), name.item['id'])
    return (1, 0, math.dist(annotation.center, name.center), name.item['id'])


def prepare_pinyin_layers(doc, layers, runs):
    """优先匹配同一列中的鸟名，有多个候选时使用当前布局的实际距离。"""
    annotations = [key for key, run in runs.items() if run.key == 'bird_species_pinyin' and run.text != MISSING_TEMPLATE_TEXT]
    if not annotations:
        return False
    names = [key for key, run in runs.items() if run.key == 'bird_species_cn' and run.text
             and all(unicodedata.name(char, '').startswith(('CJK UNIFIED IDEOGRAPH', 'CJK COMPATIBILITY IDEOGRAPH'))
                     or char == '〇' for char in run.text)]
    chains = {key: ancestors(doc, key) for key in annotations + names}
    changed = False
    for key in annotations:
        syllables = runs[key].text.split()
        candidates = []
        for name in names:
            rank = _pair_rank(layers[key], layers[name], chains)
            if rank is not None:
                candidates.append((rank, name))
        if not candidates:
            continue
        _, target = min(candidates)
        if len(runs[target].text) != len(syllables):
            continue
        aligned = _aligned_layer(layers[key], runs[key], syllables, layers[target], runs[target])
        if aligned is not None:
            layers[key].pixels.close()
            layers[key] = aligned
            changed = True
    return changed


def position_pinyin_layers(layers):
    """沿鸟名的行方向对齐。两行重叠时沿垂直方向留出空间。"""
    for key, layer in layers.items():
        name = layers.get(layer.pinyin_target)
        if name is None:
            continue
        angle = math.radians(name.rotation)
        ux, uy = math.cos(angle), math.sin(angle)
        x, y = name.center
        distance = (layer.center[1] - y)*ux - (layer.center[0] - x)*uy
        separation = (name.size[1] + layer.size[1]) / 2
        if abs(distance) < separation:
            # 两个新建的自由图层都位于画布中心，默认将拼音放在鸟名上方。
            distance = separation if distance > .5 else -separation
        # 画布拖动手柄时使用缓存像素，字格跨度也要跟随鸟名正在预览的宽度。
        width = layer.pixels.width * name.size[0] / name.pixels.width
        layers[key] = replace(layer, center=(x - distance*uy, y + distance*ux),
                              size=(width, layer.size[1]), rotation=name.rotation)
