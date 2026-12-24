"""显影后的 RGB16 处理。基础色彩、PP、品牌风格依次按各自强度混合。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import tempfile
from zipfile import BadZipFile

import numpy as np

from image_denoise.adaptive_detail import _smoothstep
from image_denoise.blend import _LUMA, mix_channels
from image_denoise.types import check_cancelled
from .sony_look_recipe import LookLayers


def style_channels(base, styled, layers, alpha, stop):
    """只改品牌端点。亮度用显示 RGB 的 Rec.709 权重，分离色差并在越界时等比回收。"""
    from image_denoise.shadow_chroma import _bands

    if not layers.advanced:
        return styled
    if not layers.color and not layers.light:
        return base

    def render(rows):
        original = base[rows].astype(np.float32) / 65535
        current = styled[rows].astype(np.float32) / 65535
        light, color = layers.light / 100, layers.color / 100
        if layers.highlights:
            # 保持白羽和高光的层次，避免 LUT 在接近白点时整片截断。
            peak = np.maximum(original @ _LUMA, current @ _LUMA)
            fade = 1 - _smoothstep(peak, .76, .99)
            light, color = light * fade, color * fade
        if layers.protect_color and alpha is not None:
            color = color * (1 - alpha[rows].astype(np.float32) / 255)
        mix_channels(original, current, light, color)
        return np.rint(current * 65535).astype(np.uint16)

    output = np.empty_like(styled)
    for area, band in _bands(styled.shape, render, 0, stop):
        output[area] = band
    return output


@dataclass
class LookStages:
    layers: LookLayers
    workspace: Path
    directory: Path | None
    stop: object
    cache: object = None
    mask: object = None
    priority: object = None
    base_table: dict | None = None
    mask_context: tuple = ()
    raw_settings: tuple = ()
    white_balance: tuple | None = None
    pp_original: object = None
    _models: tuple | None = None

    def mask_models(self):
        if self._models is None:
            from image_denoise.subject import installed_models
            found = installed_models(self.layers.refine) if self.layers.needs_mask else ()
            self._models = found if self.layers.protect_detail else found[:2]
        return self._models

    @property
    def features(self):
        return self.mask.features if self.mask and self.layers.protect_detail else ()

    def subject(self, pixels, inputs):
        from image_denoise.subject import BirdMask, detect_subject

        if self.mask is not None:
            return self.mask.alpha
        if not self.layers.needs_mask:
            return None
        models = self.mask_models()
        versions = [(str(m), m.stat().st_size, m.stat().st_mtime_ns) for m in models if m]
        identity = (inputs, pixels.shape, versions, self.layers.refine, self.mask_context)
        name = "birds-" + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        path = self.directory / f"{name}.npz" if self.directory else None
        if path and path.is_file():
            try:
                with np.load(path, allow_pickle=False) as data:
                    count = int(data["count"])
                    alpha = data["alpha"] if count else None
                    if alpha is None or (alpha.shape == pixels.shape[:2] and alpha.dtype == np.uint8):
                        features = tuple(tuple(map(int, point)) for point in data["features"].reshape(-1, 3))
                        self.mask = BirdMask(alpha, count, str(data["note"]), tuple(data["focus"]) or None, features)
            except (OSError, ValueError, KeyError, EOFError, BadZipFile):
                pass
        if self.mask is None:
            self.mask = detect_subject(pixels, models, refine=self.layers.refine, cancelled=self.stop)
            if path:
                temp = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as stream:
                        temp = Path(stream.name)
                        np.savez(stream, count=self.mask.count, note=self.mask.note, focus=self.mask.focus or (),
                                 features=np.asarray(self.mask.features, dtype=np.int32),
                                 alpha=self.mask.alpha if self.mask.count else np.empty(0, np.uint8))
                    temp.replace(path)
                except OSError:
                    if temp:
                        temp.unlink(missing_ok=True)
        check_cancelled(self.stop)
        return self.mask.alpha
