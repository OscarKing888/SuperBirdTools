"""普通导出复用预览像素的约束。不依赖窗口或 Qt 对象。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from birdstamp.export_frame_cache import path_signature
from birdstamp.decoders.preview_source import PREVIEW_SOURCE_MODE_KEY

PREVIEW_SIGNATURE = 'birdstamp_native_source_signature'
PREVIEW_BIRD_BOX = 'birdstamp_native_bird_box'
_field_values = ContextVar('preview_template_fields', default=None)


def decode_native_source(path: Path, decode):
    """为完整源图和原生预览记录同一份解码身份，读取中变化的文件不参与复用。"""
    before = path_signature(path)
    image = decode(path, decoder='auto')
    image.info.pop(PREVIEW_SIGNATURE, None)
    if before == path_signature(path):
        image.info[PREVIEW_SOURCE_MODE_KEY] = 'default'
        image.info[PREVIEW_SIGNATURE] = before
    return image


def matches_native_source(image, path: Path, size):
    # path_signature 已包含规范化源路径，兼容 macOS 目录别名以及 Windows 大小写和联接。
    return (image is not None and image.mode == 'RGB' and image.size == size
            and image.info.get(PREVIEW_SOURCE_MODE_KEY) == 'default'
            and image.info.get(PREVIEW_SIGNATURE) == path_signature(path))


@contextmanager
def capture_template_fields():
    """记录实际绘制的字段值，导出用最新元数据逐项校验，无需在预览时额外查库。"""
    fields = []
    token = _field_values.set(fields)
    try:
        yield fields
    finally:
        _field_values.reset(token)


def record_template_field(provider, text):
    fields = _field_values.get()
    if fields is not None:
        fields.append((provider, text))


def overlay_options(settings):
    from birdstamp.overlays.safe_area_options import preset_for

    platform = settings.get('platform_safe_area', 'off')
    # 同名安全区也可能改过边距，保留渲染时的实际参数。
    preset = deepcopy(preset_for(platform)) if platform != 'off' else None
    return tuple(settings.get(key) for key in (
        'draw_banner', 'draw_text', 'draw_images', 'text_scale', 'platform_safe_area', 'crop_padding_fill',
    )) + (preset,)


@dataclass(frozen=True)
class TemplatePreview:
    image: Image.Image
    source_signature: str
    payload: dict
    options: tuple
    fields: tuple
    crop_plan: tuple
    layout_size: tuple

    def reuse(self, context, settings, payload, photo_info):
        from birdstamp.gui import editor_core, editor_template
        from birdstamp.export_stage.constants import DEFAULT_PIPELINE_STAGE_ORDER, PIPELINE_STAGE_ORDER_KEY

        if (tuple(settings[PIPELINE_STAGE_ORDER_KEY]) != DEFAULT_PIPELINE_STAGE_ORDER
                or self.options != overlay_options(settings) or self.payload != payload
                or self.crop_plan != context.crop_plan or self.layout_size != context.image.size):
            return None
        box = editor_core.normalized_box_to_pixel_box(self.crop_plan[0], *self.image.size, fallback_full=True)
        if box is None:
            return None
        l, t, r, b = box
        if (r - l, b - t) != context.image.size or min(context.image.size) < 2:
            return None
        # 带自动配色的徽章还依赖外部色板，不能只靠模板文本判断。
        if any(item.get('type') == 'badge' for item in payload.get('overlays', ())):
            return None
        for provider, value in self.fields:
            if editor_template._resolve_template_field_text(provider, photo_info) != value:
                return None
        return self.image.crop(box)
