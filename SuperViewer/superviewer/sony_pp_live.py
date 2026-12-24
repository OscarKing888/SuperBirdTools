"""拖动时按可见范围取样，只作临时叠层。主图、配方和导出仍等待完整 RGB16 结果。"""
from __future__ import annotations

from functools import partial
import json
import logging
from pathlib import Path

import numpy as np

try:
    from PyQt6.QtCore import QTimer
except ImportError:
    from PyQt5.QtCore import QTimer

from app_common.image_processing_types import check_cancelled
from .sony_look_gallery import _base
from .sony_look_strength import brand_rows
from .sony_look_task import preview_image, result_is_current
from .sony_look_worker import _apply_layer, _stage_path
from .sony_pp import cube
from .sony_pp_balance import supports_balance


def _sample(folder, stage, key, strength, viewport, stop):
    import cv2

    try:
        if not result_is_current(folder):
            return
        record = json.loads((folder / "result.json").read_text("utf-8"))
        before, alpha, adaptive = _base(folder)
        if record.get("pp_signature"):
            before = np.load(folder / "pp-base.npy", mmap_mode="r", allow_pickle=False)
        h, w = before.shape[:2]
        x, y, r, b = (max(0, min(n, round(v*n))) for v, n in zip(viewport, (w, h, w, h)))
        if r <= x or b <= y:
            return
        ratio = min(1, 1100 / max(r - x, b - y))
        size = (max(1, round((r-x)*ratio)), max(1, round((b-y)*ratio)))

        def sample(array):
            check_cancelled(stop)
            return cv2.resize(array[y:b, x:r], size, interpolation=cv2.INTER_AREA)

        rgb = sample(before)
        pp = key.layers.active_pp
        if pp:
            use_wb = pp.use_wb and supports_balance(key.mode, key.look)
            balance = record.get("pp_balance") if use_wb else None
            if use_wb:
                # 白平衡需要重新显影时只等待正式结果，不把任意色温套到已显影的 RGB。
                from .sony_look_recipe import LookLayers
                old = LookLayers.read(record.get("look_layers", "{}")).active_pp
                if not old or not balance or any(getattr(old.params, k) != getattr(pp.params, k)
                                                 for k in ("kelvin", "ab", "gm")):
                    return
            token = [record.get("pp_signature"), pp.version, pp.params.color_key(), balance]
            endpoint = _stage_path(stage, "pp-full", token)
            if endpoint.exists():
                full = sample(np.load(endpoint, mmap_mode="r", allow_pickle=False))
                for rows, band in brand_rows(full, rgb, pp.strength, cancelled=stop):
                    rgb[rows] = band
            elif use_wb:
                return
            else:
                rgb = _apply_layer(rgb, cube(pp.params), pp.strength, adaptive, stop)
        if key.brand_lut and strength:
            rgb = _apply_layer(rgb, key.brand_lut, strength, adaptive, stop, layers=key.layers,
                               alpha=sample(alpha) if alpha is not None else None)
        bands = brand_rows(rgb, None, 100, display=True, adaptive=adaptive, cancelled=stop)
        return preview_image(bands, *size), (x, y, r, b), (w, h)
    except (OSError, ValueError, EOFError) as exc:
        logging.getLogger(__name__).debug("跳过 PP 拖动临时图：%s", exc)


class LivePP:
    def __init__(self, section):
        self.section = section
        self.timer = QTimer(section)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._start)
        self.showing = False

    def cancel(self):
        self.timer.stop()
        self.section._stop_helpers("pp-live")
        self.showing = False

    def request(self):
        s = self.section
        if s._want_preview and s.viewport_provider and s._stage_dir and not self.timer.isActive():
            self.timer.start(25)

    def _start(self):
        s = self.section
        key = s._selection()
        if not (s._want_preview and key and s._stage_dir and s.preview_check.isChecked()):
            return
        if any(task == "pp-live" for task, _, _ in s._helpers.values()):
            self.request()
            return
        previous = next((p for p in reversed(s._results)
                         if p._replace(layers=key.layers) == key and p.layers.before_pp() == key.layers.before_pp()
                         and p.layers.needs_mask == key.layers.needs_mask and p.layers.refine == key.layers.refine), None)
        viewport = s.viewport_provider(str(s.photo))
        if previous is None or not viewport:
            return
        strength = int(s.brand_strength.value())
        result, stage = s._results[previous], s._stage_dir

        def ready(patch):
            # 拖动时同一手势只有一个在途帧，随后取最新值。松手后必须严格匹配最终参数。
            dragging = any(field.slider.isSliderDown() for field in (s.pp.strength, *s.pp.fields.values())
                           if hasattr(field, "slider"))
            if (patch and s._want_preview and s.preview_check.isChecked() and (dragging or key == s._selection())
                    and strength == s.brand_strength.value() and viewport == s.viewport_provider(str(s.photo))):
                self.showing = True
                s.overlay_changed.emit(str(s.photo), {"partial": patch})

        fn = partial(_sample, Path(result.workspace.name), Path(stage.name), key, strength, viewport)
        s.background("pp-live", fn, ready, resources=(result.workspace, stage))
