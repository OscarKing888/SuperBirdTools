"""真实调色页的显影配方、对比、风格管理与批量工具。"""
from dataclasses import replace
from pathlib import Path
import threading

import pytest
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtGui import QIcon
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QScrollArea

from app_common.photo_edit.brand_luts import X100VI_LUTS, brand_lut_path
from app_common.photo_edit.local_luts import import_local_lut, local_lut_labels
from image_denoise.adaptive_detail import ADAPTIVE_ID
from image_denoise.types import DenoiseCancelled

from SuperViewer.superviewer import sony_look_batch as batch, sony_look_library as library
from SuperViewer.superviewer.sony_look_recipe import BUILTIN_RECIPES, LookLayers, LookRecipe
from SuperViewer.superviewer.sony_look_section import SonyLookSection
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_panel import _open


def ready(s):
    return not s._job and not s._want_preview and s._selection() in s._results


def test_color_tab_owns_development_and_navigates_all_groups(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch, choose=None)
    tabs, panel = window.image_info_tabs, window.color_adjust_panel
    legacy = tabs.indexOf(window.camera_raw_panel)
    assert legacy >= 0 and not tabs.isTabVisible(legacy)
    assert tabs.currentWidget() is panel and tabs.isTabVisible(tabs.indexOf(panel))
    assert window.findChildren(SonyLookSection) == [section]
    assert section is window._photo_edit_preview.sony_section
    assert panel.isAncestorOf(section) and not window.camera_raw_panel.isVisible()
    assert len(window.camera_raw_panel.form.groups) == 7
    scroll = panel.findChild(QScrollArea)
    curve = next(group for group in panel.groups if group.kind == "curves")
    ordered = (panel.locate_curve, section.denoise_group, section.pp.group,
               section.lut_group, panel.histogram, panel.auto_button, curve)
    assert all(scroll.widget().isAncestorOf(widget) for widget in ordered)
    assert all(a.mapTo(scroll.widget(), QPoint()).y() < b.mapTo(scroll.widget(), QPoint()).y()
               for a, b in zip(ordered, ordered[1:]))
    assert section.pp.group.parentWidget() is section and not section.pp.group.is_expanded()
    assert not scroll.widget().isAncestorOf(section.feedback)
    assert section.feedback.mapTo(panel, QPoint()).y() < scroll.y()
    assert panel.export_button.text() == "单张导出" and panel.batch_export_button.text() == "批量导出"
    assert panel.export_format is section.format
    for widget in (panel.export_format, panel.directory, panel.choose_directory, panel.export_button, panel.batch_export_button):
        assert widget.parentWidget() is panel and widget.geometry().top() > scroll.geometry().bottom()
    assert panel.export_button.y() == panel.batch_export_button.y() > panel.directory.geometry().bottom()
    assert not any("导出" in w.text() for w in section.findChildren(QPushButton))
    _wait_until(lambda: window._photo_edit.session() is not None)
    panel.locate_curve.setFocus()
    QTest.keyClick(panel.locate_curve, Qt.Key.Key_Tab)
    assert section.extra.recipe.hasFocus()
    initial = section.extra.value(), window._photo_edit.session().serial, list(calls)
    for expanded in (False, True, False):
        QTest.keyClick(panel.expand_all if expanded else panel.collapse_all, Qt.Key.Key_Space)
        QApplication.processEvents()
        assert all(g.is_expanded() == expanded for g in (*section.groups, *panel.groups))
        assert section.preview_check.isVisible() and panel.export_button.isVisible()
        QTest.keyClick(panel.locate_curve, Qt.Key.Key_Space)
        _wait_until(lambda: not panel._reveal_timer.isActive() and curve.header_button.hasFocus())
        assert 0 <= curve.mapTo(scroll.viewport(), QPoint()).y() < 10
        assert not section.pp.advanced.is_expanded()
        assert (section.extra.value(), window._photo_edit.session().serial, calls) == initial


def test_denoise_and_lut_fold_independently_without_reprocessing(window, tmp_path, monkeypatch):
    s, _, calls = _open(window, tmp_path, monkeypatch, choose=None)
    x = s.extra
    assert not x.cache_row.isVisible()
    s.detail_check.click()
    s.brand.setCurrentIndex(s.brand.findData("bird_n"))
    s.brand_strength.spin.setValue(35)
    _wait_until(lambda: ready(s) and "35%" in window.preview_panel._preview_note)
    before = list(calls)
    recipe = x.value()
    assert not x.cache_row.isVisible() and x.cache_toggle.isVisible()
    x.cache_toggle.click()
    assert x.cache_row.isVisible() and not x.more.isChecked()
    x.more.click()
    assert x.cache_row.isVisible() and x.color.isVisible()
    assert s.denoise_group.title() == "底图与降噪"
    assert s.lut_group.title() == "风格与 LUT"
    denoise = (s.mode, s.look, x.recommend, s.luma, s.chroma, s.detail_check, s.sharpen, x.subject, x.capacity)
    looks = (x.base, s.brand, s.brand_strength, x.more, x.gallery_toggle, x.color, s.import_button)
    shared = (x.recipe, x.save, s.preview_check, x.compare, s.format, window.color_adjust_panel.directory, window.color_adjust_panel.export_button, window.color_adjust_panel.batch_export_button, s.status)
    for first, second in ((False, True), (True, False), (False, False)):
        s.denoise_group.set_expanded(first)
        s.lut_group.set_expanded(second)
        QApplication.processEvents()
        assert all(w.isVisible() == first for w in denoise)
        assert all(w.isVisible() == second for w in looks)
        assert all(w.isVisible() for w in shared)
        assert x.value() == recipe and ready(s) and not s._timer.isActive()
    assert calls == before
    s.denoise_group.header_button.setFocus()
    QTest.keyClick(s.denoise_group.header_button, Qt.Key.Key_Tab)
    assert s.pp.group.header_button.hasFocus()
    QTest.keyClick(s.pp.group.header_button, Qt.Key.Key_Tab)
    assert s.lut_group.header_button.hasFocus()
    s.preview_check.setFocus()
    QTest.keyClick(s.preview_check, Qt.Key.Key_Tab)
    assert x.compare.hasFocus()
    assert s.preview_check.text() == "预览降噪与外观" and window.color_adjust_panel.export_button.text() == "单张导出"
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: s.status.text().startswith("已导出"))
    assert calls == before + [("export", ADAPTIVE_ID, "denoise", "tiff", str(tmp_path / "edited"), "bird_n", 35)]


def test_missing_pair_keeps_raw_input_and_message_available(window, tmp_path, monkeypatch):
    s, photo, _ = _open(window, tmp_path, monkeypatch, choose=None)
    s.lut_group.set_expanded(False)
    raw = s.raw
    hint = "请选择配对原片"
    s._load_choices(dict(raw=None, external=photo, looks={}, hint=hint))
    s._controls()
    assert s.raw_field.isVisible() and s.raw_field.isEnabled() and not s.mode.isVisible()
    assert s.status.isVisible() and s.status.text() == hint
    assert not s.extra.recipe.isVisible() and not s.lut_group.isVisible()
    assert window.color_adjust_panel.export_button.isVisible()
    s._load_choices(dict(raw=raw, external=photo, looks={"Standard": "ST"}))
    s._controls()
    assert s.mode.isVisible() and s.extra.recipe.isVisible() and window.color_adjust_panel.export_button.isEnabled()
    assert s.lut_group.isVisible() and not s.lut_group.is_expanded()


def test_export_uses_only_selected_development_and_respects_explicit_base(window, tmp_path, monkeypatch):
    section, source, _ = _open(window, tmp_path, monkeypatch, choose=None)
    panel, controller = window.color_adjust_panel, window._photo_edit
    assert panel._export_plan(controller.session()).look is None
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    _wait_until(lambda: controller.developed_input(str(source)) is not None)
    section.preview_check.setChecked(False)
    assert panel._export_plan(controller.session()).look.brand == "bird_n"
    panel.input.setCurrentIndex(panel.input.findData("original"))
    assert controller.developed_input(str(source)) is None
    assert panel._export_plan(controller.session()).look is None
    section.brand_strength.spin.setValue(42)
    assert panel._export_plan(controller.session()).look.strength == 42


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


@pytest.mark.parametrize("brand", ["bird_f", "x100vi-reala-ace"])
def test_preset_save_restoration_custom_chroma_and_selection_batch(window, tmp_path, monkeypatch, brand):
    s, photo, _ = _open(window, tmp_path, monkeypatch, choose=None)
    tools = s.extra
    key = import_local_lut(brand_lut_path("bird_n"))
    s._add_local_luts(local_lut_labels())
    layers = LookLayers(base_lut=key, base_strength=77, protect_detail=True, background=83,
                        color=72, light=26, highlights=True, protect_color=True, refine=True)
    recipe = LookRecipe(luma=58, chroma=99, sharpen=39, brand=brand, strength=28, layers=layers, fmt="png8")
    tools.apply(recipe)
    assert tools.value() == recipe
    assert s.luma.slider.value() == 58 and tools.base_strength.slider.value() == 77
    s.denoise_group.set_expanded(False)
    s.lut_group.set_expanded(False)
    assert tools.value() == recipe
    assert tools.save.isVisible()
    tools.save.click()
    assert tools.name.isVisible()
    tools.name.setText("林鸟 · 测试")
    tools.confirm.click()
    assert library.preferences()[0] == {"林鸟 · 测试": recipe}
    assert tools.recipe.currentText() == "林鸟 · 测试"
    s.denoise_group.set_expanded(True)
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
    window.color_adjust_panel.directory.setText(str(tmp_path))
    s.denoise_group.set_expanded(False)
    assert window.color_adjust_panel.batch_export_button.isVisible()
    window.color_adjust_panel.batch_export_button.click()
    [(selected, kwargs)] = sent
    assert selected == tuple(paths) and kwargs["cache_gb"] == 0
    plan = kwargs["recipe"]
    assert plan.look == recipe and plan.options.output_directory == str(tmp_path) and plan.png_8bit
    assert plan.state is not window._photo_edit.session().state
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


def test_gallery_zoom_persists_across_panels_without_editing_the_photo(window, tmp_path, monkeypatch):
    from SuperViewer.superviewer.sony_look_gallery import LookGallery

    window.resize(1600, 1020)
    window.image_info_tabs.setFixedWidth(530)
    s, _, calls = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    s.lut_group.set_expanded(True)
    s.extra.gallery_toggle.click()
    g = s.gallery
    grid = g.strip
    _wait_until(lambda: not grid.item(grid.count() - 1).icon().isNull(), timeout=25)
    original = s._selection(), list(calls), window._photo_edit.session().serial
    assert g.zoom.value() == 0 and not g.auto_zoom.isEnabled()
    auto_width = grid.iconSize().width()
    grid.setCurrentRow(12)
    g.zoom.setSliderDown(True)
    g.zoom.setValue(library.GALLERY_WIDTHS.index(208))
    _wait_until(lambda: grid.iconSize().width() > auto_width and grid.verticalScrollBar().maximum() > 0)
    assert grid.viewport().rect().contains(grid.visualItemRect(grid.item(12)))
    assert library.gallery_width() == 0
    g.zoom.setSliderDown(False)
    assert library.gallery_width() == 208 and g._edge == 384
    g.zoom.setFocus()
    QTest.keyClick(g.zoom, Qt.Key.Key_Right)
    assert library.gallery_width() == 224
    g.category.setCurrentText("富士 X100VI 胶片模拟")
    s.extra.gallery_toggle.click()
    s.extra.gallery_toggle.click()
    assert g.zoom_label.text() == "224 px"
    window.image_info_tabs.setFixedWidth(380)
    _wait_until(lambda: grid.width() < 350 and grid.iconSize().width() == 224)
    assert grid.horizontalScrollBar().maximum() == 0
    assert (s._selection(), calls, window._photo_edit.session().serial) == original

    # 用新实例读取同一个临时个人库，验证复选框关闭后也能跨会话恢复。
    s.extra.gallery_toggle.click()
    restored = LookGallery(s)
    restored.toggle(True)
    assert library.GALLERY_WIDTHS[restored.zoom.value()] == 224
    restored.auto_zoom.click()
    assert library.gallery_width() == 0 and restored.zoom.value() == 0
    restored.toggle(False)
    restored.deleteLater()


def test_gallery_zoom_invalid_preference_and_high_resolution(tmp_path, monkeypatch):
    import numpy as np
    from SuperViewer.superviewer import sony_look_gallery as gallery

    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    library.set_capacity(5)
    library._store("settings", "gallery_width", "损坏")
    assert library.gallery_width() == 0 and library.preferences()[2] == 5
    rgb = np.full((480, 640, 3), 32768, np.uint16)
    monkeypatch.setattr(gallery, "_base", lambda folder: (rgb, None, False))
    monkeypatch.setattr(gallery, "_apply_layer", lambda pixels, *args, **kwargs: pixels)
    for edge in (192, 384):
        image = gallery.thumbnails(None, ["bird_n"], LookLayers(), 40, lambda: False, edge=edge)["bird_n"]
        assert (image.width(), image.height()) == (edge, edge * 3 // 4)


def test_gallery_grid_follows_page_size_and_keeps_the_selected_recipe(window, tmp_path, monkeypatch):
    window.resize(1660, 1050)
    tabs = window.image_info_tabs
    tabs.setFixedWidth(520)
    s, _, calls = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    panel = window.color_adjust_panel
    area = panel.findChild(QScrollArea)
    gallery = s.gallery
    grid = gallery.strip
    s.lut_group.set_expanded(True)
    s.extra.gallery_toggle.click()

    def anchored():
        y = s.extra.switches.mapTo(area.viewport(), QPoint()).y()
        bottom = grid.mapTo(area.viewport(), grid.rect().bottomLeft()).y()
        return 0 <= y <= 8 and bottom < area.viewport().height()

    def columns():
        return sum(grid.visualItemRect(grid.item(i)).top() == 0 for i in range(grid.count()))

    def fits():
        return grid.count() and all(grid.viewport().rect().contains(grid.visualItemRect(grid.item(i)))
                                    for i in range(grid.count()))

    _wait_until(lambda: anchored() and not gallery._items["x100vi-reala-ace"].icon().isNull())
    assert grid.count() > 20 and columns() > 1
    # 首次选择显示机型与批次，网格不能被新控件推出可见区。
    gallery.choose(gallery._items["x100vi-reala-ace"])
    _wait_until(lambda: ready(s) and anchored())
    gallery.category.setCurrentText("本批胶片")
    _wait_until(lambda: fits() and grid.count() == 20 and not grid.item(19).icon().isNull())
    before = s._selection(), list(calls)
    first = columns()
    assert 1 < first < grid.count()
    assert grid.currentItem().text() == "REALA ACE"
    tabs.setFixedWidth(800)
    _wait_until(lambda: columns() > first and fits() and anchored())
    assert grid.horizontalScrollBar().maximum() == grid.verticalScrollBar().maximum() == 0
    assert panel.export_button.isVisible() and panel.export_button.y() > area.geometry().bottom()

    tabs.setFixedWidth(365)
    window.resize(1350, 780)
    _wait_until(lambda: grid.verticalScrollBar().maximum() > 0 and anchored())
    short = grid.height()
    assert grid.horizontalScrollBar().maximum() == 0
    window.resize(1350, 920)
    _wait_until(lambda: grid.height() > short + 70 and anchored())
    font = grid.font()
    font.setPointSize(18)
    grid.setFont(font)
    _wait_until(lambda: grid.gridSize().height() >= 2 * grid.fontMetrics().height() + 48)
    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_End)
    _wait_until(lambda: grid.viewport().rect().contains(grid.visualItemRect(grid.item(19))))
    assert grid.currentRow() == 19 and grid.horizontalScrollBar().maximum() == 0
    assert (s._selection(), calls) == before

    area.verticalScrollBar().setValue(0)
    tabs.setFixedWidth(540)
    _wait_until(lambda: grid.width() > 400 and not gallery._layout_timer.isActive())
    assert area.verticalScrollBar().value() == 0
    for expanded in (False, True, False, True):
        s.lut_group.set_expanded(expanded)
        QApplication.processEvents()
        assert gallery.isVisible() == expanded
    assert gallery.category.currentText() == "本批胶片" and s._selection() == before[0]


def test_gallery_grid_shrinks_for_empty_and_comparison_categories(window, tmp_path, monkeypatch):
    window.image_info_tabs.setFixedWidth(520)
    s, _, _ = _open(window, tmp_path, monkeypatch)
    s.lut_group.set_expanded(True)
    s.brand.setCurrentIndex(s.brand.findData("x100vi-reala-ace"))
    _wait_until(lambda: ready(s))
    s.extra.gallery_toggle.click()
    gallery = s.gallery
    grid = gallery.strip
    gallery.category.setCurrentText("同胶片对比")
    _wait_until(lambda: grid.count() == 2 and grid.visualItemRect(grid.item(1)).left() > 0)
    assert grid.height() == grid.gridSize().height() + 2 * grid.frameWidth()
    assert grid.item(0).text().count("\n") == 2
    gallery.category.setCurrentText("本地")
    _wait_until(lambda: grid.height() <= grid.fontMetrics().height() + 20)
    assert not gallery._items and grid.item(0).text() == "此分类暂无风格"
    s.extra.gallery_toggle.click()
    s.extra.gallery_toggle.click()
    assert gallery.category.currentText() == "本地"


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


def test_x100vi_gallery_only_lists_builtin_films_and_keeps_favorites(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch)
    _wait_until(lambda: ready(s))
    source = tmp_path / "富士 X100VI 胶片模拟.cube"
    source.write_bytes(brand_lut_path("x100vi-reala-ace").read_bytes())
    local = import_local_lut(source)
    s._add_local_luts(local_lut_labels())
    from SuperViewer.superviewer import sony_look_gallery as gallery

    before = s._selection()
    second = threading.Event()
    resume = threading.Event()
    render = gallery._apply_layer

    def hold_second(rgb, key, *args, **kwargs):
        if key == "x100vi-provia":
            second.set()
            assert resume.wait(10)
        return render(rgb, key, *args, **kwargs)

    monkeypatch.setattr(gallery, "_apply_layer", hold_second)
    g = s.gallery
    g.category.setCurrentText("富士 X100VI 胶片模拟")
    s.extra.gallery_toggle.click()
    assert local.startswith("local-") and local not in g._items
    assert tuple(g._items) == tuple(X100VI_LUTS) and g.strip.count() == 20
    assert g.strip.item(0).text() == "REALA ACE"
    try:
        _wait_until(lambda: second.is_set() and not g.strip.item(0).icon().isNull())
        assert g.strip.item(1).icon().isNull()
    finally:
        resume.set()
    _wait_until(lambda: all(not item.icon().isNull() for item in g._items.values()), timeout=20)
    old = g._icon_request
    assert s._selection() == before
    g.choose(g.strip.item(0))
    _wait_until(lambda: ready(s))
    assert s.brand.currentData() == "x100vi-reala-ace" and not g.manage.isVisible()
    g.favorite.click()
    g.category.setCurrentText("收藏")
    assert list(g._items) == ["x100vi-reala-ace"]
    g._show_icon(old, "x100vi-provia", "上一组中迟到的结果")
    assert g.strip.item(0).toolTip() == "X100VI · REALA ACE"
    g.category.setCurrentText("富士")
    assert {"bird_f", "land_f", "fuji-astia-100f", "x100vi-reala-ace"} <= g._items.keys()
    g.category.setCurrentText("本地")
    assert list(g._items) == [local] and s._selection().brand_lut == "x100vi-reala-ace"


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
    s.lut_group.set_expanded(False)
    assert canvas.look_overlay is None
    s.lut_group.set_expanded(True)
    assert g.isVisible() and s._selection() == current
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
    assert s.brand.itemData(s.brand.count() - 1) == next(reversed(s.brand_labels))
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
    window.color_adjust_panel.directory.setFocus()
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
