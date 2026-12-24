"""调色与 Camera RAW 共用的底图选择。文件查找、来源校验和读像素仅在工作线程执行。"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path

import numpy as np

from app_common.image_pixels import probe_image
from app_common.image_processing_types import check_cancelled
from app_common.photo_edit.pipeline import resolve_input
from app_common.photo_edit.storage import EditConflict, PhotoEditState


def automatic_denoised_input(state, cancelled, destination=None):
    """首次发现可验证的降噪文件时，继承当前调节作为新版本的起点，不改原图配方。"""
    if state.active != "original" or len(state.inputs) != 1:
        return None
    from image_denoise.preview import denoise_preview_history_path, find_denoised_preview
    from .denoise_controller import current_denoise_options

    try:
        if not destination:
            found = find_denoised_preview(state.source, current_denoise_options(), cancelled=cancelled,
                                          history_path=denoise_preview_history_path(), verified_only=True)
            if found is None or found.legacy:
                return None
            destination = found.path
        check_cancelled(cancelled)
        candidate = PhotoEditState.from_dict(state.source, state.to_dict())
        candidate.use_denoised(destination)
        probe_image(resolve_input(candidate))
        check_cancelled(cancelled)
        return candidate.current
    except (OSError, ValueError, EditConflict) as exc:
        logging.getLogger(__name__).warning("调色未采用未通过验证的降噪成片 %s: %s", state.source, exc)
        return None


@dataclass(frozen=True)
class CameraRawInput:
    """只引用一次已完成的显影。预览、自动调节和导出都读取同一份 RGB16 端点。"""
    source: str
    workspace: object
    strength: int
    size: tuple[int, int]
    label: str
    display: object = field(default=None, compare=False, repr=False)
    output_format: str = ""

    @property
    def key(self):
        return f"{self.workspace.name}/{self.strength}"

    def _record(self):
        from .sony_look_worker import verify_result_inputs
        record = json.loads((Path(self.workspace.name) / "result.json").read_text(encoding="utf-8"))
        verify_result_inputs(record, recheck_acr=True)
        if (record["width"], record["height"]) != self.size:
            raise EditConflict("Camera RAW 显影尺寸已变化，请重新预览")
        return record

    def validate(self):
        self._record()

    @property
    def provenance(self):
        record = self._record()
        fields = {name: record[name] for name in (
            "source", "look", "mode", "denoise_strengths", "denoise_detail_preset", "denoise_sharpen_amount",
            "base_lut", "base_lut_strength", "brand_lut", "look_layers", "base_signature", "acr_signature")
            if name in record}
        if "brand_lut" in fields:
            fields["brand_lut_strength"] = self.strength
        if "look_layers" in fields or fields.get("mode") == "heif" or (self.output_format and "mode" in fields):
            from .sony_look_xmp import development_recipe
            recipe = development_recipe(fields, self.output_format or "png")
            if self.output_format or recipe.layers.pp or recipe.mode == "heif":
                fields["look_recipe"] = json.loads(recipe.to_json())
                fields["pp_wb_note"] = record.get("pp_wb_note", "")
        return {"development": fields}

    def read_rgba(self, cancelled):
        from .sony_look_strength import result_rows
        record = self._record()
        width, height = self.size
        pixels = np.empty((height, width, 4), np.float32)
        for rows, band in result_rows(self.workspace.name, record, strength=self.strength, cancelled=cancelled):
            np.divide(band, np.float32(65535), out=pixels[rows, :, :3])
            pixels[rows, :, 3] = 1
        return pixels


class CameraRawInputs:
    """每侧持有一份显影底图，任务另持引用。换图不会在 Windows 读取映射时删除目录。"""
    def __init__(self, section, ab):
        self.section = section
        self.ab = ab
        self._inputs = {}

    def select(self, preview, base):
        if base is None:
            self._inputs.pop(preview, None)
        else:
            self._inputs[preview] = base
        self.section.retain_resources(preview, (base.workspace,) if base else ())

    def clear_active(self):
        # 主动切换编辑底图时，导出也要退出显影，包含关闭预览后尚未渲染的选择。
        self.section.use_development = False
        self.select(self.ab.active_panel(), None)

    def current(self, source, consumer=None):
        base = self._inputs.get(consumer if consumer in (self.ab.a_panel.preview, self.ab.b_panel.preview)
                                else self.ab.active_panel())
        if base and source and os.path.normcase(os.path.abspath(source)) == base.source:
            return base
        return None

    def clear(self):
        for preview in list(self._inputs):
            self.select(preview, None)
