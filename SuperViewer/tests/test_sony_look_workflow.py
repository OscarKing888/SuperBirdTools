"""真实 Camera RAW 面板中的配方、对比、风格管理与批量工具。"""
from dataclasses import replace
from pathlib import Path
import threading

import pytest
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtGui import QIcon
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from app_common.photo_edit.brand_luts import brand_lut_path
from app_common.photo_edit.local_luts import import_local_lut, local_lut_labels
from image_denoise.types import DenoiseCancelled

from SuperViewer.superviewer import sony_look_batch as batch, sony_look_library as library
from SuperViewer.superviewer.sony_look_recipe import BUILTIN_RECIPES, LookLayers, LookRecipe
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_panel import _open


def ready(s):
    return not s._job and not s._want_preview and s._selection() in s._results


def test_profile_follows_current_raw_and_camera_look_exclusion(window, tmp_path, monkeypatch):
    from SuperViewer.superviewer.sony_look_profile import PROFILE_KEY

    s, photo, _ = _open(window, tmp_path, monkeypatch, choose=None)
    s.preview_check.setChecked(False)
    x = s.extra
    name = "A1M2 · Adobe Color 近似"
    recipe = BUILTIN_RECIPES[name]
    assert x.recipe.findData(name) < 0
    with pytest.raises(ValueError, match="A1M2"):
        x.apply(recipe)
    info = dict(raw=s.raw, looks={"Standard": "ST", "FL": "FL"}, shot="Standard", external=photo, as_shot=True)
    s._load_choices(dict(info, base_profile=True))
    s._controls()
    assert x.recipe.findData(name) > 0
    assert not x.base.model().item(x.base.findData(PROFILE_KEY)).isEnabled()
    s.mode.setCurrentIndex(s.mode.findData("raw"))
    s.look.setCurrentIndex(s.look.findData("as-shot"))
    x.base.setCurrentIndex(x.base.findData(PROFILE_KEY))
    assert x.value().look == "none" and x.value().layers.base_lut == PROFILE_KEY
    s.mode.setCurrentIndex(s.mode.findData("denoise"))
    assert x.value().look == "none" and x.value().layers.base_lut == PROFILE_KEY
    s.look.setCurrentIndex(s.look.findData("FL"))
    assert x.base.currentData() == ""
    x.apply(recipe)
    assert x.value() == recipe
    bird = "A1M2 · 拍鸟轻调色"
    x.recipe.setCurrentIndex(x.recipe.findData(bird))
    x.apply_current()
    assert x.value() == BUILTIN_RECIPES[bird]
    assert x.value().layers.refine and x.value().layers.protect_color and x.value().strength == 32
    s.mode.setCurrentIndex(s.mode.findData("external"))
    assert not x.base.currentData() and not x.base.model().item(x.base.findData(PROFILE_KEY)).isEnabled()
    s._load_choices(info)
    assert x.recipe.findData(bird) == -1
    assert x.base.findData(PROFILE_KEY) < 0 and x.recipe.findData(name) < 0


def test_preset_save_restoration_custom_chroma_and_selection_batch(window, tmp_path, monkeypatch):
    s, photo, _ = _open(window, tmp_path, monkeypatch, choose=None)
    tools = s.extra
    key = import_local_lut(brand_lut_path("bird_n"))
    s._add_local_luts(local_lut_labels())
    layers = LookLayers(base_lut=key, base_strength=77, protect_detail=True, background=83,
                        color=72, light=26, highlights=True, protect_color=True, refine=True)
    recipe = LookRecipe(luma=58, chroma=99, sharpen=39, brand="bird_f", strength=28, layers=layers, fmt="png8")
    tools.apply(recipe)
    assert tools.value() == recipe
    assert s.luma.slider.value() == 58 and tools.base_strength.slider.value() == 77
    s.set_expanded(False)
    s.set_expanded(True)
    assert tools.value() == recipe
    tools.save.click()
    tools.name.setText("林鸟 · 测试")
    tools.confirm.click()
    assert library.preferences()[0] == {"林鸟 · 测试": recipe}
    assert tools.recipe.currentText() == "林鸟 · 测试"
    s.luma.slider.setValue(62)
    assert tools.recipe.currentText() == "自定义" and s.detail_check.isChecked()
    assert tools.value() == replace(recipe, luma=62)
    tools.recipe.setCurrentIndex(tools.recipe.findData("林鸟 · 测试"))
    tools.apply_current()
    assert tools.value() == recipe
    paths = [str(photo.with_suffix(".ARW")), str(tmp_path / "下张.ARW")]
    sent = []
    monkeypatch.setattr(window._file_list, "selected_photo_paths", lambda: paths)
    monkeypatch.setattr(window._denoise, "start_for_paths", lambda inputs, **kw: sent.append((inputs, kw)))
    s.directory.setText(str(tmp_path))
    tools.batch.click()
    assert sent == [(paths, {"recipe": recipe, "directory": str(tmp_path), "cache_gb": 0})]
    s.set_target(photo, "B")
    _wait_until(lambda: s.raw)
    assert tools.layer_values() == LookLayers()
    s.format.setCurrentIndex(s.format.findData("tiff"))
    s.set_target(photo, "")
    _wait_until(lambda: s.raw)
    assert tools.value() == recipe
    tools.save.click()
    tools.delete.click()
    assert library.preferences()[0]
    tools.delete.click()
    assert not library.preferences()[0]


def test_builtin_preset_changes_only_once_and_broken_lut_cannot_replace_settings(window, tmp_path, monkeypatch):
    s, _, calls = _open(window, tmp_path, monkeypatch, choose=None)
    recipe = BUILTIN_RECIPES["白羽高光保护"]
    s.extra.apply(recipe)
    _wait_until(lambda: ready(s))
    assert s.extra.value() == recipe
    assert len([entry for entry in calls if entry[0] == "render"]) == 1
    with pytest.raises(ValueError, match="缺失"):
        s.extra.apply(replace(recipe, layers=LookLayers(base_lut="丢失")))
    assert s.extra.value() == recipe
    s.chroma.spin.setValue(77)
    assert s.extra.layer_values().protect_detail and s._selection().sharpen == 40
    s.detail_check.click()
    assert not s.extra.layer_values().protect_detail and s.extra.layer_values().protect_color
    s.detail_check.click()
    assert s._selection().strengths == (60, 77) and s.extra.layer_values().protect_detail


def test_gallery_samples_same_zoomed_region_of_source_and_subject_mask(monkeypatch):
    import numpy as np
    from SuperViewer.superviewer import sony_look_gallery as gallery

    rgb = np.zeros((6, 8, 3), np.uint16)
    rgb[:, 4:, 0] = 65535
    alpha = np.arange(48, dtype=np.uint8).reshape(6, 8)
    monkeypatch.setattr(gallery, "_base", lambda folder: (rgb, alpha, False))

    def check(pixels, *args, **kwargs):
        assert np.array_equal(kwargs["alpha"], alpha[:3, 4:])
        return pixels

    monkeypatch.setattr(gallery, "_apply_layer", check)
    image = gallery.thumbnails(None, ["bird_n"], LookLayers(), 40, lambda: False,
                               viewport=(.5, 0., 1., .5))["bird_n"]
    assert (image.width(), image.height()) == (4, 3)
    assert image.pixelColor(0, 0).red() == 255


def test_gallery_hover_does_not_select_and_personal_lut_confirm_delete(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    source = tmp_path / "富士本地.cube"
    source.write_bytes(brand_lut_path("bird_f").read_bytes())
    key = import_local_lut(source)
    s._add_local_luts(local_lut_labels())
    s.extra.gallery_toggle.click()
    g = s.gallery
    g.category.setCurrentText("本地")
    _wait_until(lambda: g.strip.count() == 1 and not g.strip.item(0).icon().isNull())
    icon = g.strip.item(0).icon()
    size = g.strip.iconSize()
    assert icon.pixmap(size, QIcon.Mode.Selected).toImage() == icon.pixmap(size).toImage()
    current = s._selection()
    g.hover(g.strip.item(0))
    canvas = window.preview_panel.canvas
    _wait_until(lambda: canvas.look_overlay and "hover" in canvas.look_overlay.layer)
    assert s._selection() == current
    g.cancel_hover()
    assert canvas.look_overlay is None
    g.choose(g.strip.item(0))
    _wait_until(lambda: ready(s))
    assert s.brand.currentData() == key and g.manage.isVisible()
    old_icon = g.strip.item(0).icon().cacheKey()
    g.name.setText("输入中")
    s.viewport_provider = lambda source: (.25, 0., .5, .5)
    canvas.viewport_interacted.emit()
    _wait_until(lambda: g.strip.item(0).icon().cacheKey() != old_icon and not g.strip.item(0).icon().isNull())
    assert g.name.text() == "输入中" and s.brand.currentData() == key
    g.favorite.click()
    assert library.preferences()[1] == {key}
    g.name.setText("我的淡色")
    g.rename.click()
    assert s.brand.currentText() == "本地 · 我的淡色" and s.extra.base.findText("本地 · 我的淡色") >= 0
    g.remove.click()
    assert local_lut_labels()
    g.remove.click()
    assert s.brand.currentData() == "" and key not in local_lut_labels() and source.exists()
    assert library.preferences()[1] == set()


def test_return_to_second_viewport_when_personal_lut_was_removed(window, tmp_path, monkeypatch):
    from app_common.photo_edit.local_luts import update_local_lut

    s, photo, _ = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    key = import_local_lut(brand_lut_path("bird_f"))
    s._add_local_luts(local_lut_labels())
    s.brand.setCurrentIndex(s.brand.findData(key))
    _wait_until(lambda: ready(s))
    original = s._viewport
    s.set_target(photo, "B")
    _wait_until(lambda: s.raw)
    update_local_lut(key, None)
    s.brand.removeItem(s.brand.findData(key))
    s.set_target(photo, original)
    _wait_until(lambda: s.raw)
    assert not s.preview_check.isChecked() and s.extra.recipe.currentIndex() == 0
    assert "不可用" in s.status.text() and not s._want_preview


def test_snapshot_drag_and_key_release_do_not_affect_underlying_pixels(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    canvas = window.preview_panel.canvas
    s.comparison.capture()
    s.extra.compare.click()
    s.brand.setCurrentIndex(s.brand.findData("bird_n"))
    _wait_until(lambda: ready(s) and canvas.look_overlay is not None)
    original = canvas._source_pixmap
    assert original.toImage().pixelColor(5, 5).red() == 96
    canvas.setFocus()
    window.activateWindow()
    QApplication.processEvents()
    before = canvas.viewport_state()
    QTest.keyPress(canvas, Qt.Key.Key_Backslash)
    assert canvas.look_overlay.held
    assert canvas.look_overlay.layer["reference"].pixelColor(5, 5).red() == 148
    QTest.keyRelease(canvas, Qt.Key.Key_Backslash)
    assert not canvas.look_overlay.held
    QTest.keyPress(canvas, Qt.Key.Key_Backslash)
    s.directory.setFocus()
    QApplication.processEvents()
    assert not canvas.look_overlay.held
    canvas.setFocus()
    QTest.keyRelease(canvas, Qt.Key.Key_Backslash)
    end = QPoint(round(canvas.width() * .25), canvas.height() // 2)
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=canvas.rect().center())
    QTest.mouseMove(canvas, end)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
    assert canvas.look_overlay.fraction == pytest.approx(.25, abs=.02)
    assert canvas.viewport_state() == before
    assert canvas._source_pixmap is original
    exported = canvas.render_source_pixmap_with_overlays().toImage()
    assert exported.pixelColor(1, 2).red() == 96
    s.preview_check.click()
    assert canvas.look_overlay is None


def test_stale_helper_keeps_workspace_until_background_reader_stops(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    workspace = s._results[s._selection()].workspace
    seen = []
    started, release = threading.Event(), threading.Event()

    def read(stop):
        started.set()
        assert release.wait(5)
        assert stop()
        return 1

    s.background("reference", read, seen.append, resources=(workspace,))
    _wait_until(started.is_set)
    try:
        s.set_target(None)
        assert Path(workspace.name).exists()
    finally:
        release.set()
    _wait_until(lambda: not s._helpers)
    assert not Path(workspace.name).exists() and not seen


def test_batch_snapshots_each_photo_and_stops_without_removing_success(tmp_path, monkeypatch):
    files = [tmp_path / f"鸟片{i}.ARW" for i in range(4)]
    calls, outputs = [], []
    recipe = BUILTIN_RECIPES["拍鸟标准"]

    def render(raw, options, directory, size, stop):
        assert options == recipe
        calls.append(raw)
        if raw == files[1]:
            raise ValueError("此照片不可用")
        if raw == files[2]:
            raise DenoiseCancelled("取消")
        return raw.with_suffix(".png")

    monkeypatch.setattr(batch, "_render_one", render)
    results = batch.apply_recipes([files[0], *files], recipe, "", 0, cancelled=lambda: False,
                                  on_result=outputs.append, progress=lambda *args: None)
    assert calls == files[:3] and results == outputs
    assert [r.status for r in results] == ["success", "failed"]


def test_external_batch_resolves_each_sibling_and_unchanged_strength(tmp_path, monkeypatch):
    recipe = LookRecipe(mode="external", detail="off", brand="bird_c", strength=24)
    args_list = []
    monkeypatch.setattr(batch, "_run", lambda action, folder, args, stop: args_list.append(args))
    monkeypatch.setattr(batch, "export_look", lambda raw, *args, **kwargs: raw.with_suffix(".tif"))
    for name in ("一", "二"):
        raw = tmp_path / f"{name}.ARW"
        raw.touch()
        with pytest.raises(ValueError, match="同名"):
            batch._render_one(raw, recipe, "", 0, lambda: False)
        raw.with_suffix(".png").touch()
        batch._render_one(raw, recipe, "", 0, lambda: False)
        args = args_list[-1]
        assert args[args.index("--external") + 1].samefile(raw.with_suffix(".png"))
        assert args[args.index("--brand-strength") + 1] == 24
