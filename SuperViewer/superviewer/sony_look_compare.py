"""主图对比控制。基准共享当前照片的浮点预测，始终由同一全幅显影路径生成。"""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import tempfile

import numpy as np

try:
    from PyQt6.QtCore import QSignalBlocker
    from PyQt6.QtGui import QImage
    from PyQt6.QtWidgets import QCheckBox, QPushButton, QSizePolicy
except ImportError:
    from PyQt5.QtCore import QSignalBlocker
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QCheckBox, QPushButton, QSizePolicy

from app_common.image_processing_types import check_cancelled
from .sony_look_controls import _row, _combo
from .sony_look_task import NO_LOOK, read_look_preview, render_look
from .sony_look_recipe import DEFAULT_LAYERS


def _read_mask(folder, stop):
    path = folder / "subject.npy"
    if not path.is_file():
        return None
    mask = np.load(path, allow_pickle=False, mmap_mode="r")
    h, w = mask.shape
    image = QImage(w, h, getattr(QImage, "Format", QImage).Format_RGBA8888)
    if image.isNull():
        raise MemoryError("内存不足，无法查看主体蒙版")
    data = image.bits()
    data.setsize(h * image.bytesPerLine())
    rgba = np.frombuffer(data, np.uint8).reshape(h, w, 4)
    for row in range(0, h, 256):
        check_cancelled(stop)
        area = slice(row, row + 256)
        rgba[area, :, :3] = (255, 33, 56)
        rgba[area, :, 3] = mask[area] >> 1
    return image


def _read_reference(key, folder, stage, kind, stop):
    if kind == "mask":
        return _read_mask(folder, stop)
    if kind == "base" or kind == "unstyled" and not (key.layers.base_lut or key.layers.active_pp):
        return read_look_preview(folder, stop, brand_strength=0 if key.brand_lut else 100)[0]
    if kind == "source" and key.mode == "heif":
        key = key._replace(layers=DEFAULT_LAYERS)
    elif kind == "source":
        key = key._replace(mode="raw", look=NO_LOOK, external=None, strengths=None, detail_preset=False,
                           sharpen=None, layers=DEFAULT_LAYERS)
    elif kind == "pure":
        key = key._replace(look=NO_LOOK, detail_preset=False, sharpen=None, layers=DEFAULT_LAYERS)
    else:
        key = key._replace(layers=replace(key.layers.before_pp(), base_lut="", base_strength=100))
    with tempfile.TemporaryDirectory(prefix="superviewer-reference-") as name:
        image, _ = render_look(key.raw, key.look, key.mode, key.external, Path(name), stop, stage_cache=stage,
                               strengths=key.strengths, detail_preset=key.detail_preset,
                               sharpen=key.sharpen, layers=key.layers)
        return image


class LookComparison:
    def __init__(self, section, form):
        self.section = s = section
        self.choice = _combo(s.output_area, "对比基准", 12)
        self.choice.setSizePolicy(getattr(QSizePolicy, "Policy", QSizePolicy).Minimum,
                                  self.choice.sizePolicy().verticalPolicy())
        for key, name in (("source", "原片 · 标准 RAW"), ("pure", "纯降噪"), ("unstyled", "未叠加 LUT"),
                          ("base", "品牌 LUT 前"), ("snapshot", "已固定的成片")):
            self.choice.addItem(name, key)
        self.pin = QPushButton("固定当前", s.output_area)
        self.pin.setToolTip("记下当前成片，改参数后仍可用它作对比。切换照片后释放。")
        self.split = QCheckBox("左右分割", s.output_area)
        self.split.setChecked(True)
        self.split.setToolTip("左侧是对比基准，右侧是当前成片。拖动中线移动分割位置。按住反斜杠键查看整张基准图。")
        self.row = _row(s.output_area, self.split, self.pin, wrap=True)
        form.addRow("对比基准", self.choice)
        form.addRow(self.row)
        self.set_visible(False)
        self.reference = self.snapshot = self.identity = None
        self.held = False
        s.extra.compare.toggled.connect(self.changed)
        s.extra.mask.toggled.connect(self.changed)
        self.choice.currentIndexChanged.connect(self.changed)
        self.split.toggled.connect(self.changed)
        self.pin.clicked.connect(self.capture)
        s.extra.compare.setToolTip("选择对比基准，可拖动分割线。按住反斜杠键临时查看基准，松开还原。")

    def set_visible(self, visible):
        self.section._row_visible(self.choice, visible)
        self.row.setVisible(visible)

    def available(self):
        s = self.section
        key = s._selection()
        return (not s._suspended and not s._closing and s.preview_check.isChecked() and key in s._results
                and not s._want_preview and s._results[key].brand_strength == (s.brand_strength.value() if key.brand_lut else 100))

    def hold(self, state):
        self.held = state
        self.changed()

    def capture(self):
        if not self.available():
            self.section._message("请等待当前成片完成")
            return
        s = self.section
        self.snapshot = s._results[s._selection()].image
        with QSignalBlocker(s.extra.mask):
            s.extra.mask.setChecked(False)
        with QSignalBlocker(self.choice):
            self.choice.setCurrentIndex(self.choice.findData("snapshot"))
        self.changed()
        s._message("已固定当前成片，可继续调节参数进行对比")

    def clear(self, *, reset=False, keep_overlay=False):
        s = self.section
        s._stop_helpers("reference")
        self.held = False
        if s.photo and not keep_overlay:
            s.overlay_changed.emit(str(s.photo), None)
        if reset:
            self.identity = self.reference = self.snapshot = None
            with QSignalBlocker(s.extra.mask):
                s.extra.mask.setChecked(False)
            with QSignalBlocker(s.extra.compare):
                s.extra.compare.setChecked(False)
            with QSignalBlocker(self.choice):
                self.choice.setCurrentIndex(0)
            self.set_visible(False)

    def _display(self, kind, image):
        s = self.section
        if image is None:
            if kind == "mask":
                s._message("当前没有可显示的鸟体蒙版")
            elif kind == "snapshot":
                s._message("请先固定一张成片")
            return
        current = s._results[s._selection()].image
        if abs(image.width() * current.height() / (current.width() * image.height()) - 1) > .012:
            s._message("基准与成片的画幅不同，已跳过分割对比")
            return
        layer = {"mask": image} if kind == "mask" else {"reference": image, "split": self.split.isChecked()}
        s.overlay_changed.emit(str(s.photo), layer)

    def changed(self, *_):
        s = self.section
        enabled = s.extra.compare.isChecked()
        self.set_visible(enabled and bool(s.raw))
        if not self.available():
            return
        key = s._selection()
        mask = key.layers.needs_mask and s.extra.mask.isChecked() and not self.held
        kind = "mask" if mask else self.choice.currentData()
        s.overlay_changed.emit(str(s.photo), None)
        if not (mask or self.held or enabled and self.split.isChecked()):
            s._stop_helpers("reference")
            return
        if kind == "pure" and key.mode != "denoise":
            s._stop_helpers("reference")
            s._message("纯降噪对比需要内置降噪")
            return
        if kind == "snapshot":
            s._stop_helpers("reference")
            self._display(kind, self.snapshot)
            return
        result = s._results[key]
        # 临时目录名在一次显影期间稳定。对象地址可能在释放后立即复用。
        identity = (kind, result.workspace.name)
        if kind == "source":
            try:
                stamp = key.raw.stat()
                identity = (kind, key.raw, stamp.st_size, stamp.st_mtime_ns, stamp.st_ino)
            except OSError:
                s._stop_helpers("reference")
                s._message("无法读取原片，请检查文件位置后重试")
                return
        if identity == self.identity:
            s._stop_helpers("reference")
            self._display(kind, self.reference)
            return
        self.reference = self.identity = None
        stage = s._stage_dir

        def ready(image):
            if not self.available() or key != s._selection():
                return
            self.reference, self.identity = image, identity
            self._display(kind, image)

        fn = partial(_read_reference, key, Path(result.workspace.name), Path(stage.name) if stage else None, kind)
        s.background("reference", fn, ready, resources=(stage, result.workspace))
