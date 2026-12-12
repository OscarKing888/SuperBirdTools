"""离屏主窗口曲线拖动基准。仅通过指定文件的 pytest 命令运行，所有编辑都在临时副本上进行。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import time

import numpy as np
from PIL import Image
import pytest
import tifffile
from PyQt6.QtWidgets import QScrollArea

from app_common.photo_edit.model import AdjustmentStep
from benchmark.env_report import file_sha256
from image_denoise.export import _prepare_sidecar
from SuperViewer.superviewer.photo_edit_live import CurveFrame
from SuperViewer.tests.test_directory_selection_responsiveness import _APP, _wait_until, window


def _gradient(path, *, denoise):
    w, h = (8640, 5760) if denoise else (6000, 4000)
    row = np.linspace(0, 255, w, dtype=np.uint8)
    pixels = np.broadcast_to(np.column_stack((row, row[::-1], row // 2)), (h, w, 3))
    Image.fromarray(pixels).save(path, quality=90)
    if denoise:
        target = path.parent / "denoised" / f"{path.stem}_denoised.tif"
        target.parent.mkdir()
        row = np.linspace(0, 65535, w, dtype=np.uint16)
        values = np.broadcast_to(np.column_stack((row, row[::-1], row // 2)), (h, w, 3))
        tifffile.imwrite(target, values, photometric="rgb")
        _prepare_sidecar(path, target.with_suffix(".xmp"), w, h)


@pytest.mark.parametrize("case", ("24MP", "DSC01182.ARW", "DSC08031.jpg", "DSC00286.HIF",
                                  "denoised16", "camera-lut"))
def test_drag(window, tmp_path, monkeypatch, case):
    original = Path(__file__).with_name(case)
    if original.suffix:
        if not original.is_file() or original.stat().st_size < 1024:
            pytest.skip("本机无完整样片")
        digest = file_sha256(original)
        path = tmp_path / original.name
        shutil.copyfile(original, path)
    else:
        path = tmp_path / "曲线测试.jpg"
        _gradient(path, denoise=case == "denoised16")
    window.resize(1740, 1050)
    window.show()
    window._on_file_selected_from_list(str(path))
    ctl, panel, preview = window._photo_edit, window.color_adjust_panel, window.preview_panel
    window.image_info_tabs.setCurrentWidget(panel)
    _wait_until(lambda: ctl.session(str(path)) is not None, 30)
    if case == "denoised16":
        assert ctl.session().state.current.mode == "denoised"
    if case == "camera-lut":
        recipe = ctl.session().state.current.recipe.validated()
        recipe.camera["exposure"] = .45
        recipe.steps = [AdjustmentStep("levels"), AdjustmentStep("colorLookup", {"builtin": "bird_n"})]
        ctl.edit(recipe)
    panel.collapse_all.click()
    panel.locate_curve.click()
    group = next(group for group in panel.groups if group.kind == "curves")
    group.enabled.click()
    _wait_until(lambda: preview._full_preview_loaded and not ctl._render_active, 60)
    slider = group.form.band_editors[1].slider
    panel.findChild(QScrollArea).ensureWidgetVisible(slider)
    _APP.processEvents()
    # 统计实际绘制到画布的不同帧，不额外调用 grab()，也不把鼠标事件计成画面。
    painted = []
    paint = CurveFrame.paint
    def track(frame, painter, rect):
        shown = paint(frame, painter, rect)
        if shown and (not painted or painted[-1][0] != frame.image.cacheKey()):
            painted.append((frame.image.cacheKey(), time.perf_counter()))
        return shown
    monkeypatch.setattr(CurveFrame, "paint", track)
    count = 0
    start = due = time.perf_counter()
    slider.setSliderDown(True)
    while (now := time.perf_counter()) - start < 1.5:
        if now >= due:
            slider.setValue(20 - abs(count % 80 - 40))
            count += 1
            due = now + 1 / 60
        _APP.processEvents()
        time.sleep(.001)
    released = time.perf_counter()
    slider.setSliderDown(False)
    _wait_until(lambda: preview._full_preview_loaded, 60)
    complete = time.perf_counter()
    if original.suffix:
        assert file_sha256(original) == digest
    times = [t for _, t in painted if t <= released]
    result = dict(sample=case, size=preview.get_preview_image_size(), inputs=count, painted=len(times),
                  fps=round(len(times) / (released-start), 1),
                  first_ms=round((times[0]-start)*1000, 1) if times else None,
                  final_ms=round((complete-released)*1000, 1))
    print("\ncurve-preview", json.dumps(result, ensure_ascii=False))
    assert times and preview.canvas._curve_frame is None
