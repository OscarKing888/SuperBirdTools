"""真实面板、临时四图和工作目录生命周期。"""
from dataclasses import replace
import threading

import numpy as np
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from app_common.photo_edit.brand_luts import apply_brand_lut
from SuperViewer.superviewer import sony_look_section as ui, sony_look_worker as worker
from SuperViewer.superviewer.sony_look_library import preferences, save_recipe
from SuperViewer.superviewer.sony_look_xmp import read_look
from SuperViewer.superviewer.sony_pp import PictureProfile, cube
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_panel import _open
from SuperViewer.tests.test_sony_look_workflow import ready


def test_pp_selection_and_saved_recipe_keep_source_and_independent_lut(window, tmp_path, monkeypatch):
    s, photo, calls = _open(window, tmp_path, monkeypatch, choose=None)
    p = s.pp
    assert not p.group.is_expanded()
    QTest.keyClick(p.group.header_button, Qt.Key.Key_Space)
    assert p.value is None and not p.enabled.isChecked() and not p.advanced.is_expanded()
    s.brand.setCurrentIndex(s.brand.findData("bird_n"))
    s.brand_strength.spin.setValue(57)
    p.choice.setCurrentIndex(p.choice.findData("astia_a"))
    assert p.value == PictureProfile.select("astia_a")
    assert p.value.label in p.group.title()
    assert not p.wb.isEnabled() and "额外叠加" in p.summary.text()
    assert s.mode.currentData() == "external" and s.look.currentData() == "Standard"
    assert s.brand.currentData() == "bird_n" and s.brand_strength.value() == 57
    s.mode.setCurrentIndex(s.mode.findData("raw"))
    assert p.standard.isVisible()
    p.standard.click()
    assert s.look.currentData() == "none" and p.wb.isEnabled()
    p.wb.click()
    p.strength.spin.setValue(41)
    p.fields["G"].spin.setValue(5)
    assert p.value.custom and p.value.params.G == 5 and p.value.use_wb
    p.fields["knee"].setCurrentText("Auto")
    assert p.value.params.point_pct is None and not p.fields["slope"].isEnabled()
    _wait_until(lambda: ready(s))
    recipe = s.extra.value()
    before = list(calls)
    for _ in range(2):
        QTest.keyClick(p.advanced.header_button, Qt.Key.Key_Space)
        assert p.advanced.is_expanded()
        p.group.set_expanded(False)
        p.group.set_expanded(True)
        p.advanced.set_expanded(False)
    QApplication.processEvents()
    assert ready(s) and s.extra.value() == recipe and before == calls
    save_recipe("绿叶与蓝天", recipe)
    assert preferences()[0]["绿叶与蓝天"] == recipe
    p.save.click()
    _wait_until(lambda: "外观配方已保存" in s.status.text())
    assert read_look(s.raw, lambda: False) == recipe
    p.reset.click()
    assert p.value == PictureProfile.select("astia_a", use_wb=True)
    p.enabled.click()
    assert not s._selection().layers.active_pp and p.choice.currentData() == ""
    p.load.click()
    _wait_until(lambda: s.extra.value() == recipe)
    s.set_target(photo, "B")
    _wait_until(lambda: s.raw is not None)
    assert p.value is None
    s.set_target(photo, "")
    _wait_until(lambda: s.raw is not None)
    assert s.extra.value() == recipe
    s.set_target(tmp_path / "不同照片.ARW", "")
    assert p.value is None


def test_four_way_sync_uses_original_and_never_commits_comparison(window, tmp_path, monkeypatch):
    s, photo, calls = _open(window, tmp_path, monkeypatch, choose=None)
    pixels = np.random.default_rng(7).integers(0, 65536, (480, 640, 3), dtype="u2")
    monkeypatch.setattr(worker, "_standard_raw_pixels", lambda *a, **kw: pixels)

    def render(raw, look, mode, external, folder, cancelled, **kw):
        worker.render(raw, look, mode, folder, layers=kw["layers"], stage_cache=kw["stage_cache"],
                      brand_lut=kw["brand_lut"], keep_brand_base=True, write_proxy=False)
        return ui.read_look_preview(folder, cancelled, brand_strength=kw["brand_strength"])

    monkeypatch.setattr(ui, "render_look", render)
    s.mode.setCurrentIndex(s.mode.findData("raw"))
    s.pp.standard.click()
    s.pp.enabled.click()
    s.brand.setCurrentIndex(s.brand.findData("bird_n"))
    _wait_until(lambda: ready(s))
    recipe = s.extra.value()
    result = s.current_result()
    sidecar = photo.with_suffix(".xmp")
    initial = sidecar.read_bytes() if sidecar.exists() else None
    library = preferences()
    s.pp.compare.click()
    dialog = s.pp.dialog
    canvas = dialog.canvas
    _wait_until(lambda: len(canvas.frames) == 4)
    pp = apply_brand_lut(pixels, cube(recipe.layers.pp.params))
    expected = (pixels, apply_brand_lut(pixels, "bird_n"), pp, apply_brand_lut(pp, "bird_n"))
    for frame, expected_pixels in zip(canvas.frames, expected):
        assert (frame.width(), frame.height()) == (640, 480)
        assert frame.pixelColor(42, 43).getRgb()[:3] == tuple(expected_pixels[43, 42] >> 8)
    canvas.zoom(3)
    old = QPointF(canvas.center)
    origin = canvas._cell(3).center().toPoint()
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=origin)
    QTest.mouseMove(canvas, origin + QPoint(20, -10))
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=origin + QPoint(20, -10))
    assert canvas.center != old and canvas._cell(0).size() == canvas._cell(3).size()
    QTest.keyClick(canvas, Qt.Key.Key_Left)
    dialog.close()
    assert not canvas.frames and s.extra.value() == recipe and s.current_result() is result
    assert (sidecar.read_bytes() if sidecar.exists() else None) == initial and preferences() == library


def test_stale_pp_never_replaces_newest_preview(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    gate = threading.Event()
    original = ui.render_look
    shown = []
    s.applied.connect(lambda *_: shown.append(s.pp.value.strength))

    def delayed(*args, **kwargs):
        gate.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(ui, "render_look", delayed)
    s.pp.enabled.click()
    _wait_until(lambda: s._action == "render")
    snapshot = s.pp.value
    for amount in (77, 33, 51):
        s.pp.strength.spin.setValue(amount)
    gate.set()
    _wait_until(lambda: ready(s))
    assert shown == [51] and s._selection().layers.pp == replace(snapshot, strength=51)
