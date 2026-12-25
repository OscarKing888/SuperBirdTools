"""调色工作区的固定进度、风格入口和原有配方兼容。"""
from pathlib import Path
from threading import Event

import numpy as np
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication, QScrollArea
import pytest
import tifffile

from app_common.photo_edit.model import AdjustmentStep, Recipe
from app_common.photo_edit.native import render_pixels
from SuperViewer.superviewer import sony_look_section as ui, sony_look_worker as worker
from SuperViewer.superviewer.sony_look_progress import RenderProgress
from SuperViewer.superviewer.sony_look_xmp import read_look
from SuperViewer.superviewer.sony_style_catalog import effect_labels
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_panel import _open
from SuperViewer.tests.test_sony_look_workflow import ready


def test_progress_stays_reachable_on_scroll_cancel_and_retry(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    panel = window.color_adjust_panel
    scroll = panel.findChild(QScrollArea)
    render = ui.render_look
    started, release = Event(), Event()

    def hold(*args, **kwargs):
        folder = Path(args[4])
        RenderProgress(folder).tiles(3, 8)
        started.set()
        assert release.wait(12)
        return render(*args, **kwargs)

    monkeypatch.setattr(ui, "render_look", hold)
    s.mode.setCurrentIndex(s.mode.findData("denoise"))
    f = s.feedback
    try:
        _wait_until(lambda: started.is_set() and f.bar.value() == 37)
        assert f.stage.text() == "内置降噪" and f.percent.text() == "37%"
        assert f.bar.isVisible() and f.timer.isActive()
        assert panel.pending_source.isVisible() and "内置降噪" in panel.pending_source.text()
        before = f.mapTo(panel, QPoint())
        for group in s.groups:
            group.set_expanded(False)
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        QApplication.processEvents()
        assert f.mapTo(panel, QPoint()) == before and f.y()+f.height() <= scroll.y()
        assert s.cancel_button.isVisible() and s.cancel_button.isEnabled()
        s.cancel_button.click()
        assert not f.timer.isActive() and f.row.isHidden()
    finally:
        release.set()
    _wait_until(lambda: s._job is None)
    assert not s._results and panel.input.isVisible()
    monkeypatch.setattr(ui, "render_look", render)
    s.mode.setCurrentIndex(s.mode.findData("raw"))
    _wait_until(lambda: ready(s))
    assert f.row.isHidden() and not f.timer.isActive()
    assert "37%" not in s.status.text() and not s.cancel_button.isVisible()


def test_unified_style_picker_preserves_optional_ordered_layer(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    panel = window.color_adjust_panel
    group = next(g for g in panel.groups if g.kind == "colorLookup")
    assert group.isHidden() and not group.step_id
    assert all(s.brand.findData(key) >= 0 for key in effect_labels())
    assert s.pp.group.isVisible() and not s.pp.group.is_expanded()
    s.extra.xmp.click()
    assert s.pp.save.isVisible() and s.pp.compare.isVisible()
    s.brand.setCurrentIndex(s.brand.findData("effect-warm"))
    _wait_until(lambda: ready(s))
    s.extra.gallery_toggle.click()
    s.gallery.category.setCurrentText("内置滤镜")
    assert list(s.gallery._items) == list(effect_labels())
    other = next(key for key in effect_labels() if key != "effect-warm")
    s.brand.setCurrentIndex(s.brand.findData(other))
    assert s.gallery.strip.currentItem() is s.gallery._items[other] and s.gallery._key == other
    s.brand.setCurrentIndex(s.brand.findData("effect-warm"))
    assert s.gallery.strip.currentItem() is s.gallery._items["effect-warm"]
    s.extra.more.click()
    s.extra.layer_button.click()
    _wait_until(lambda: group.isVisible() and group.is_expanded() and group.step_id)
    assert s.extra.value().brand == "effect-warm"
    recipe = panel._session().state.current.recipe
    assert [step.kind for step in recipe.steps] == ["colorLookup"]
    panel.undo_button.click()
    _wait_until(lambda: group.isHidden())
    assert not panel._session().state.current.recipe.steps
    assert s.extra.value().brand == "effect-warm"


@pytest.mark.parametrize("key", list(effect_labels()))
def test_effect_matches_previous_lookup_processor(key):
    base = np.random.default_rng(117).integers(0, 65536, (8, 21, 3), dtype=np.uint16)
    rgba = np.ones((*base.shape[:2], 4), np.float32)
    rgba[..., :3] = base / np.float32(65535)
    step = AdjustmentStep("colorLookup", {"builtin": key.removeprefix("effect-")})
    styled = render_pixels(rgba, Recipe(steps=[step]).validated())
    actual = worker._apply_layer(base, key, 100, False, None)
    np.testing.assert_array_equal(actual, np.rint(styled[..., :3]*65535))


def test_effect_export_and_restore(tmp_path, monkeypatch):
    raw = tmp_path / "暖色.ARW"
    base = np.random.default_rng(6).integers(0, 65536, (18, 27, 3), dtype=np.uint16)
    tifffile.imwrite(raw, base, photometric="rgb")
    monkeypatch.setattr(worker, "_standard_raw_pixels", lambda *a, **k: base.copy())
    worker.render(raw, "none", "raw", tmp_path, brand_lut="effect-warm", keep_brand_base=True, write_proxy=False)
    dest = tmp_path / "我的暖色.tif"
    worker.export(tmp_path, dest, brand_strength=67)
    recipe = read_look(dest, lambda: False)
    assert (recipe.brand, recipe.strength) == ("effect-warm", 67)
    np.testing.assert_array_equal(tifffile.imread(dest),
                                  worker._apply_layer(base, recipe.brand, recipe.strength, False, None))
