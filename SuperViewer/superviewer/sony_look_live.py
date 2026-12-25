"""在上一次显影的品牌 LUT 前取样。临时叠层只作视觉反馈，不发布成片或更改配方。"""
from __future__ import annotations

from functools import partial
import json
import logging
from pathlib import Path
import sqlite3

import numpy as np

try:
    from PyQt6.QtCore import QTimer
except ImportError:
    from PyQt5.QtCore import QTimer

from app_common.image_processing_types import check_cancelled
from .sony_look_gallery import _base
from .sony_look_strength import brand_rows
from .sony_look_task import preview_image, result_is_current
from .sony_look_worker import _apply_layer


def compatible_base(previous, key):
    """与全幅显影复用同一底图条件，PP、白平衡、主体蒙版或降噪变化均需另算。"""
    return (previous._replace(brand_lut=key.brand_lut, layers=key.layers) == key
            and previous.layers.before_brand() == key.layers.before_brand()
            and previous.layers.needs_mask == key.layers.needs_mask
            and previous.layers.refine == key.layers.refine)


def _sample(folder, previous, key, strength, viewport, stop):
    import cv2

    try:
        check_cancelled(stop)
        if not compatible_base(previous, key) or not result_is_current(folder):
            return
        info = json.loads((folder / "result.json").read_text("utf-8"))
        # CLI 单次渲染的 pixels 可能已带风格，绝不将其当作无风格的底图。
        stored = info.get("brand_lut_strength", 100)
        if not info.get("brand_base") and (previous.brand_lut or info.get("brand_lut")) and stored:
            return
        base, alpha, adaptive = _base(folder)
        w, h = info["width"], info["height"]
        if base.dtype != np.uint16 or base.shape != (h, w, 3):
            return
        if alpha is not None and (alpha.dtype != np.uint8 or alpha.shape != (h, w)):
            return
        x, y, r, b = (max(0, min(n, round(v * n))) for v, n in zip(viewport, (w, h, w, h)))
        if x >= r or y >= b:
            return
        # 适应窗口时限制预览计算量。放大看细节时保留暗部校色与量化的上下文。
        edge = max(r - x, b - y)
        scale = min(1., 1100 / edge)
        # 整倍降采样可直接合并相邻像素，尤其适用于全幅 RAW 的适应窗口预览。
        factor = (edge + 1099) // 1100
        if edge // factor >= 800 and (r - x) % factor == (b - y) % factor == 0:
            scale = 1 / factor
        margin = 48 if adaptive and scale == 1 else 0
        left, top, right, bottom = max(0, x - margin), max(0, y - margin), min(w, r + margin), min(h, b + margin)
        size = max(1, round((right - left) * scale)), max(1, round((bottom - top) * scale))

        def crop(array):
            check_cancelled(stop)
            area = array[top:bottom, left:right]
            return cv2.resize(area, size, interpolation=cv2.INTER_AREA) if scale < 1 else area

        rgb = crop(base)
        full, amount = rgb, 100
        if key.brand_lut and strength:
            if previous == key and info.get("brand_base") and stored == 100:
                endpoint = np.load(folder / "pixels.npy", mmap_mode="r", allow_pickle=False)
                if endpoint.shape != base.shape or endpoint.dtype != np.uint16:
                    return
                full, amount = crop(endpoint), strength
            else:
                full = _apply_layer(rgb, key.brand_lut, strength, adaptive, stop, layers=key.layers,
                                    alpha=crop(alpha) if alpha is not None else None)
        bands = brand_rows(full, rgb, amount, display=True, adaptive=adaptive, cancelled=stop)
        image = preview_image(bands, *size)
        if margin:
            image = image.copy(x - left, y - top, r - x, b - y)
        check_cancelled(stop)
        if result_is_current(folder):
            return image, (x, y, r, b), (w, h)
    except (OSError, ValueError, EOFError, KeyError, sqlite3.Error, cv2.error) as exc:
        # 缓存失效或个人库被移除时，由正式显影报告错误或重新生成，不中断预览。
        logging.getLogger(__name__).debug("跳过 LUT 临时预览：%s", exc)


class LiveLUT:
    def __init__(self, section):
        self.section = section
        self.timer = QTimer(section)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._start)
        self._pending = self._layer = None
        section.overlay_changed.connect(self._overlay_changed)

    def _overlay_changed(self, _source, layer):
        if layer is not self._layer:
            self._layer = None

    @property
    def showing(self):
        return self._layer is not None

    def cancel(self):
        self.timer.stop()
        self._pending = None
        s = self.section
        s._stop_helpers("lut-live")
        if self.showing:
            self._layer = None
            if s.photo:
                s.overlay_changed.emit(str(s.photo), None)

    def viewport_changed(self):
        if self._pending:
            self.request()

    def _target(self):
        s = self.section
        if (s._closing or s._suspended or not s.photo or not s._want_preview or not s.preview_check.isChecked()
                or not s.viewport_provider or not s._results):
            return
        if getattr(s, "live_lut_allowed", None) and not s.live_lut_allowed():
            return
        key = s._selection()
        if not key:
            return
        strength = int(s.brand_strength.value()) if key.brand_lut else 100
        result = s._results.get(key)
        if result and result.brand_strength == strength:
            return
        viewport = s.viewport_provider(str(s.photo))
        if viewport and any(compatible_base(old, key) for old in reversed(s._results)):
            return s._revision, key, strength, viewport

    def request(self):
        target = self._target()
        if target == self._pending:
            return
        self.cancel()
        if target:
            self._pending = target
            self.timer.start(20)

    def _start(self):
        s, target = self.section, self._pending
        if not target:
            return
        if target != self._target():
            self.request()
            return
        # 取消较慢的在途任务后仍由父级持有线程，待 finished 再取最新选择。
        if any(kind == "lut-live" for kind, _, _ in s._helpers.values()):
            self.timer.start(20)
            return
        _, key, strength, viewport = target
        previous = key if key in s._results else next(p for p in reversed(s._results) if compatible_base(p, key))
        workspace = s._results[previous].workspace

        def ready(patch):
            if not patch or self._pending is not target or target != self._target():
                return
            if getattr(s, "live_lut_allowed", None) and not s.live_lut_allowed(patch[2]):
                return
            self._layer = {"partial": patch, "lut_live": True}
            s.overlay_changed.emit(str(s.photo), self._layer)

        fn = partial(_sample, Path(workspace.name), previous, key, strength, viewport)
        s.background("lut-live", fn, ready, resources=(workspace,))
