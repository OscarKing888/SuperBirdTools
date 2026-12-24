"""真实窗口中的曲线交互、临时显影输入和全分辨率交接。"""
import threading

import numpy as np
from PIL import Image
import pytest
import tifffile
from PyQt6.QtCore import QPoint, QRect, QRectF, Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QScrollArea

from app_common.exif_io.photo_meta import PhotoMetaDataXMP
from app_common.photo_edit.model import AdjustmentStep, Recipe
from app_common.photo_edit.native import render_pixels
from app_common.photo_edit.qt_controls import CurveEditor
from app_common.photo_edit.storage import BAKED_FIELD, RecipeStore
from image_denoise.export import _prepare_sidecar
from SuperViewer.superviewer import photo_edit_live
from SuperViewer.superviewer.sony_look_worker import NO_LOOK
from SuperViewer.tests.test_directory_selection_responsiveness import _wait_until, window
from SuperViewer.tests.test_photo_edit_preview import select, rendered
from SuperViewer.tests.test_sony_look_panel import _open

pytest.importorskip("app_common.photo_edit._native")


def _show_legacy_camera_page(window):
    # 仅在兼容性测试里恢复旧页，继续验证两种曲线和同一编辑会话。
    tabs, camera = window.image_info_tabs, window.camera_raw_panel
    index = tabs.indexOf(camera)
    assert index >= 0 and not tabs.isTabVisible(index)
    tabs.setTabVisible(index, True)
    tabs.setCurrentWidget(camera)
    return camera


def _curve(window):
    panel = window.color_adjust_panel
    window.image_info_tabs.setCurrentWidget(panel)
    panel.collapse_all.click()
    panel.locate_curve.click()
    _wait_until(lambda: not panel._reveal_timer.isActive())
    group = next(g for g in panel.groups if g.kind == "curves")
    if not group.enabled.isChecked():
        group.enabled.click()
    _wait_until(lambda: window.preview_panel._full_preview_loaded and not window._photo_edit._render_active)
    panel.findChild(QScrollArea).ensureWidgetVisible(group.form.band_editors[1])
    return group.form


def _center(canvas):
    center = canvas._display_rect().center().toPoint()
    return canvas.grab(QRect(center.x(), center.y(), 1, 1)).toImage().pixelColor(0, 0).red()


def _expected_red(controller, rgb):
    pixels = np.array([[(*rgb, 255)]], dtype=np.float32) / 255
    result = render_pixels(pixels, controller.session().state.current.recipe)
    return round(result[0, 0, 0] * 255)


@pytest.mark.parametrize("camera_raw", [False, True])
def test_curve_histogram_stays_during_drag_and_updates_from_final_preview(window, tmp_path, camera_raw):
    photo = tmp_path / "曲线直方图.png"
    Image.new("RGB", (640, 400), (95, 110, 125)).save(photo)
    select(window, photo)
    if camera_raw:
        panel = _show_legacy_camera_page(window)
        panel.form.groups["曲线"].set_expanded(True)
        form = panel.form
    else:
        panel = window.color_adjust_panel
        form = _curve(window)
    editor = form.curve_editor
    graph = editor.graph
    preview = window.preview_panel
    _wait_until(lambda: graph.histogram_paths and preview._full_preview_loaded)
    before = graph.histogram_paths
    slider = editor.band_editors[1].slider
    slider.setSliderDown(True)
    slider.setValue(16)
    _wait_until(lambda: preview.canvas._curve_frame is not None)
    assert graph.histogram_paths is before
    slider.setSliderDown(False)
    _wait_until(lambda: preview._full_preview_loaded and graph.histogram_paths is not before)
    assert graph.histogram_paths is panel.histogram.histogram_paths
    # 直方图按浮点区间计数，画布则四舍五入为 8 位，两者可能相差一档。
    sample = np.array([[[95, 110, 125, 255]]], dtype=np.float32) / 255
    output = render_pixels(sample, window._photo_edit.session().state.current.recipe)
    expected = np.minimum(255, (output[0, 0, :3] * 256).astype(int))
    assert [c.argmax() for c in panel.histogram.histogram["channels"]] == list(expected)
    assert rendered(preview) > 95 and abs(rendered(preview) - expected[0]) <= 1
    panel.undo_button.click()
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == 95)
    assert panel.histogram.histogram["channels"][0].argmax() == 95
    assert graph.histogram_paths == before


@pytest.mark.parametrize("mode", ["point", "mixed", "spatial"])
def test_camera_point_curve_previews_before_color_and_keeps_full_image(window, tmp_path, mode):
    path = tmp_path / "分区与参数曲线.png"
    Image.new("RGB", (1200, 800), (95, 90, 75)).save(path)
    select(window, path)
    ctl, panel, preview = window._photo_edit, _show_legacy_camera_page(window), window.preview_panel
    recipe = Recipe(steps=[AdjustmentStep("invert")])
    recipe.camera.update(exposure=.25, curveShadows=12)
    if mode == "mixed":
        recipe.steps.append(AdjustmentStep("vibrance", {"vibrance": 16}))
    if mode == "spatial":
        recipe.camera["vignetteAmount"] = -50
    ctl.edit(recipe)
    panel.form.groups["曲线"].set_expanded(True)
    graph = panel.form.curve_editor.graph
    panel.findChild(QScrollArea).ensureWidgetVisible(graph)
    _wait_until(lambda: graph.isVisible() and preview._full_preview_loaded)
    original = preview.canvas._source_pixmap
    before = ctl.session().state.current.recipe.validated()
    start = graph._point(graph.points[2]).toPoint()
    QTest.mousePress(graph, Qt.MouseButton.LeftButton, pos=start)
    for offset in (5, 12):
        QTest.mouseMove(graph, start - QPoint(0, offset))
        _wait_until(lambda: preview.canvas._curve_frame is not None and not ctl.curve_preview.reading
                    and not ctl.curve_preview._pending)
        assert ctl.curve_preview.dragging and preview.canvas._source_pixmap is original
        assert not preview._full_preview_loaded and graph.preview_band == 1
        assert not preview.edit_before() and preview.preview_source_mode() == "edited"
        if offset == 5:
            first = _center(preview.canvas)
    # 提高中灰后再反相，实际显示应变暗。检查混合通道和依赖完整构图的暗角。
    live = _center(preview.canvas)
    assert live < first
    if mode == "mixed":
        window.image_info_tabs.setCurrentWidget(window.color_adjust_panel)
    else:
        QTest.mouseRelease(graph, Qt.MouseButton.LeftButton, pos=start - QPoint(0, 12))
    _wait_until(lambda: preview._full_preview_loaded and not ctl.curve_preview.dragging)
    assert preview.canvas._curve_frame is None and not ctl.session().history.gesture_active
    assert preview.get_preview_image_size() == (1200, 800)
    assert abs(live - _center(preview.canvas)) <= 1
    expected = ctl.renderer(ctl.session().snapshot(), proxy=False).display_image
    assert preview.canvas._source_pixmap.toImage().convertToFormat(expected.format()) == expected
    ctl.flush()
    _wait_until(lambda: not ctl._saving)
    assert RecipeStore().load(path).current.recipe == ctl.session().state.current.recipe
    if mode == "mixed":
        serial = ctl.session().serial
        window.image_info_tabs.setCurrentWidget(panel)
        QTest.mouseMove(graph, start + QPoint(0, 10))
        assert ctl.session().serial == serial
        QTest.mouseRelease(graph, Qt.MouseButton.LeftButton, pos=start)
    ctl.undo()
    assert ctl.session().state.current.recipe == before


@pytest.mark.parametrize("graph", [False, True])
@pytest.mark.parametrize("suffix", [None, "colorBalance", "channelMixer"])
def test_curve_drag_paints_during_gesture_and_commits_one_exact_frame(
        window, tmp_path, monkeypatch, graph, suffix):
    path = tmp_path / "分区调节.png"
    Image.new("RGB", (1440, 960), (85, 92, 70)).save(path)
    select(window, path)
    ctl, preview = window._photo_edit, window.preview_panel
    recipe = ctl.session().state.current.recipe.validated()
    recipe.camera["exposure"] = .25
    if suffix:
        recipe.steps.append(AdjustmentStep(suffix, {"midtones": [2, -3, 1]} if suffix == "colorBalance" else {}))
    ctl.edit(recipe)
    form = _curve(window)
    canvas = preview.canvas
    preview.set_display_scale_percent(100)
    canvas.apply_viewport_state((canvas.viewport_state()[0], (.55, .48)))
    view = canvas.viewport_state()
    original = _center(canvas)
    pixmap = canvas._source_pixmap
    initial = ctl.session().state.current.recipe.validated()
    calls = []
    render = ctl.renderer

    def tracked(snapshot, **kwargs):
        calls.append(kwargs["proxy"])
        return render(snapshot, **kwargs)
    def no_decode(*args, **kwargs):
        raise AssertionError("已准备的曲线输入不应再次解码")
    monkeypatch.setattr(ctl, "renderer", tracked)
    monkeypatch.setattr(photo_edit_live, "render_recipe", no_decode)
    slider = form.band_editors[1].slider
    curve = form.findChild(CurveEditor)
    start = curve._point(curve.points[2]).toPoint()
    if graph:
        QTest.mousePress(curve, Qt.MouseButton.LeftButton, pos=start)
    else:
        slider.setSliderDown(True)
    for offset in (6, 13, 18):
        if graph:
            QTest.mouseMove(curve, start - QPoint(0, offset))
        else:
            slider.setValue(offset)
        _wait_until(lambda: canvas._curve_frame is not None and not ctl.curve_preview.reading
                    and not ctl.curve_preview._pending)
        current = _center(canvas)
        if offset == 6:
            first = canvas._curve_frame.image
            snapshot = first.copy()
        if offset == 13 and suffix != "channelMixer":
            assert ctl.curve_preview._buffers.spare is not None
        # 第三帧允许回收已撤下的第一帧，但不能改写其他读取者保留的画面。
        assert first == snapshot
        assert current > original
        original = current
        assert not calls and not preview._full_preview_loaded
        assert canvas._source_pixmap is pixmap and canvas.viewport_state() == view
        assert canvas.render_source_pixmap_with_overlays().toImage().pixelColor(5, 5) == pixmap.toImage().pixelColor(5, 5)
    if graph:
        QTest.mouseRelease(curve, Qt.MouseButton.LeftButton, pos=start - QPoint(0, 18))
    else:
        slider.setSliderDown(False)
    _wait_until(lambda: preview._full_preview_loaded)
    assert calls == [False] and canvas._curve_frame is None
    assert preview.get_preview_image_size() == (1440, 960)
    assert canvas.viewport_state() == view
    assert abs(_center(canvas) - original) <= 1
    expected = render(ctl.session().snapshot(), proxy=False).display_image
    assert canvas._source_pixmap.toImage().convertToFormat(expected.format()) == expected
    window.color_adjust_panel.undo_button.click()
    assert ctl.session().state.current.recipe == initial


def test_full_view_with_mixed_color_steps_has_a_ready_sample_for_the_first_drag(window, tmp_path, monkeypatch):
    path = tmp_path / "自然饱和度.png"
    Image.new("RGB", (1600, 1200), (70, 94, 57)).save(path)
    select(window, path)
    ctl, preview = window._photo_edit, window.preview_panel
    ctl.edit(Recipe(steps=[AdjustmentStep("vibrance", {"vibrance": 12})]))
    slider = _curve(window).band_editors[1].slider
    preview.canvas.fit_to_window()
    sampled = []
    real = photo_edit_live._mixed_sample
    def trace(*args, **kwargs):
        sampled.append(args[0].shape)
        return real(*args, **kwargs)
    monkeypatch.setattr(photo_edit_live, "_mixed_sample", trace)
    slider.setSliderDown(True)
    slider.setValue(11)
    _wait_until(lambda: preview.canvas._curve_frame is not None)
    assert not sampled, (preview.canvas._display_rect(), preview.canvas.contentsRect(), list(ctl.cache._items))
    assert _center(preview.canvas) == _expected_red(ctl, (70, 94, 57))
    slider.setSliderDown(False)
    _wait_until(lambda: preview._full_preview_loaded)


@pytest.mark.parametrize("interrupt", ["before", "playback", "shutdown", "release", "switch", "tab", "side"])
def test_late_curve_frame_cannot_overwrite_another_view(window, tmp_path, monkeypatch, interrupt):
    path = tmp_path / "迟到.png"
    Image.new("RGB", (400, 300), (100, 120, 60)).save(path)
    select(window, path)
    if interrupt == "side":
        window.ab_preview.enabled.setChecked(True)
        window.ab_preview.activate("b")
    slider = _curve(window).band_editors[1].slider
    ctl, panel = window._photo_edit, window.preview_panel
    started, release = threading.Event(), threading.Event()
    real = photo_edit_live.render_curve_frame
    def blocked(*args):
        result = real(*args)
        started.set()
        assert release.wait(4)
        return result
    monkeypatch.setattr(photo_edit_live, "render_curve_frame", blocked)
    slider.setSliderDown(True)
    slider.setValue(5)
    _wait_until(started.is_set)
    try:
        for i in range(6, 14):
            slider.setValue(i)
        assert ctl.curve_preview._pending[1] == ctl.session().serial
        if interrupt == "before":
            panel.set_edit_before(True)
        elif interrupt == "playback":
            window._photo_edit_preview.set_suspended(True)
        elif interrupt == "shutdown":
            ctl.request_shutdown()
            assert not ctl.is_shutdown_done()
        elif interrupt == "release":
            slider.setSliderDown(False)
            _wait_until(lambda: panel._full_preview_loaded)
        elif interrupt == "tab":
            window.image_info_tabs.setCurrentWidget(window.image_info_panel)
        elif interrupt == "side":
            window.ab_preview.activate("a")
        else:
            other = tmp_path / "切换.png"
            Image.new("RGB", (320, 200), (20, 30, 60)).save(other)
            window._on_file_selected_from_list(str(other))
            _wait_until(lambda: panel._full_preview_loaded and rendered(panel) == 20)
    finally:
        release.set()
    _wait_until(lambda: not ctl.curve_preview.reading)
    assert panel.canvas._curve_frame is None and ctl.curve_preview._pending is None
    if interrupt == "before":
        _wait_until(lambda: panel._full_preview_loaded)
        assert panel.edit_before() and rendered(panel) == 100
    elif interrupt == "release":
        assert panel._full_preview_loaded and rendered(panel) == _expected_red(ctl, (100, 120, 60))
    elif interrupt == "switch":
        assert rendered(panel) == 20 and panel.source_identity_path() == str(other)
    elif interrupt in ("tab", "side"):
        _wait_until(lambda: panel._full_preview_loaded)
        assert rendered(panel) == _expected_red(ctl, (100, 120, 60))
        assert not ctl.session().history.gesture_active
        assert window.preview_a.canvas._curve_frame is None
    elif interrupt == "playback":
        assert ctl.session().dirty
        ctl.flush(for_close=True)
        _wait_until(lambda: not ctl._saving)
        assert not ctl.unsafe_drafts()
        assert RecipeStore().load(path).current.recipe == ctl.session().state.current.recipe


def test_visible_table_region_matches_full_rgb_alpha_and_fractional_zoom():
    pixels = np.random.default_rng(9).integers(0, 256, (360, 560, 4), dtype=np.uint8)
    pixels[:, :, 3] = np.maximum(pixels[:, :, 3], 1)
    recipe = Recipe(steps=[
        AdjustmentStep("curves", {"master": [{"input": 0, "output": .06}, {"input": .4, "output": .5},
                                             {"input": 1, "output": 1}]}),
        AdjustmentStep("brightnessContrast", {"brightness": 16, "contrast": 5}),
        AdjustmentStep("exposure", {"exposure": -.4}),
        AdjustmentStep("levels"),
        AdjustmentStep("colorBalance", {"shadows": [3, -1, 3]}),
        AdjustmentStep("invert"),
        AdjustmentStep("posterize", {"levels": 19}),
    ], camera_enabled=False)
    view = QRectF(-511.75, -222.5, 1680., 1080.)
    visible = QRectF(0, 0, 320, 224)
    actual = photo_edit_live._table_frame(pixels, recipe, view, visible, None)
    assert actual.image.width() < 120 and actual.image.height() < 80
    source = pixels[..., [2, 1, 0, 3]].astype(np.float32) / 255
    reference = photo_edit_live.CurveFrame(photo_edit_live.display_image(render_pixels(source, recipe), None))
    def draw(frame):
        image = QImage(320, 224, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            assert frame.paint(painter, view)
        data = image.constBits()
        data.setsize(image.sizeInBytes())
        return np.frombuffer(data, np.uint8).copy()
    np.testing.assert_allclose(draw(actual), draw(reference), atol=1)


def test_keyboard_curve_steps_refresh_now_and_render_once_after_repeat(window, tmp_path, monkeypatch):
    source = tmp_path / "键盘调整.png"
    Image.new("RGB", (600, 400), (96, 90, 50)).save(source)
    select(window, source)
    control = _curve(window).band_editors[1]
    ctl, panel = window._photo_edit, window.preview_panel
    calls = []
    renderer = ctl.renderer

    def tracked(snapshot, **kwargs):
        calls.append(kwargs["proxy"])
        return renderer(snapshot, **kwargs)

    monkeypatch.setattr(ctl, "renderer", tracked)
    for offset in (5, 8, 11):
        control.spin.setValue(offset)
        _wait_until(lambda: panel.canvas._curve_frame is not None and not ctl.curve_preview.reading
                    and not ctl.curve_preview._pending)
        assert _center(panel.canvas) == _expected_red(ctl, (96, 90, 50))
    assert not calls
    _wait_until(lambda: panel._full_preview_loaded)
    assert calls == [False] and rendered(panel) == _expected_red(ctl, (96, 90, 50))
    window.color_adjust_panel.undo_button.click()
    assert control.value() == 8


def test_cold_drag_borrows_only_matching_full_default_display_and_finishes_at_high_precision(
        window, tmp_path, monkeypatch):
    source = tmp_path / "立即拖动.jpg"
    Image.new("RGB", (1600, 1000), (105, 110, 132)).save(source, quality=98)
    select(window, source)
    ctl, preview = window._photo_edit, window.preview_panel
    _wait_until(lambda: preview._original_preview is not None)
    slider = _curve(window).band_editors[1].slider
    assert preview.cached_curve_original(str(source), {**ctl.session().state.fingerprint, "size": 0}) is None
    ctl.cache.clear()
    def unexpected_render(*args, **kwargs):
        raise AssertionError("已有完整画面，不应再解码")
    monkeypatch.setattr(photo_edit_live, "render_recipe", unexpected_render)
    slider.setSliderDown(True)
    slider.setValue(15)
    _wait_until(lambda: preview.canvas._curve_frame is not None)
    value = _center(preview.canvas)
    assert value > 105 and not ctl.cache._items
    slider.setSliderDown(False)
    _wait_until(lambda: preview._full_preview_loaded)
    assert abs(rendered(preview) - value) <= 1 and ctl.cache._items


def test_first_validation_failure_rejects_cached_drag_until_release(window, tmp_path):
    source = tmp_path / "已变化.png"
    Image.new("RGB", (400, 300), (96, 90, 50)).save(source)
    select(window, source)
    slider = _curve(window).band_editors[1].slider
    ctl, panel = window._photo_edit, window.preview_panel
    Image.new("RGB", (450, 310), (35, 30, 50)).save(source)
    slider.setSliderDown(True)
    slider.setValue(5)
    _wait_until(lambda: ctl.curve_preview._failed)
    slider.setValue(8)
    assert not ctl.curve_preview._pending and not panel.canvas._curve_frame
    slider.setSliderDown(False)
    _wait_until(lambda: "失败" in panel._preview_note)
    assert not panel._full_preview_loaded and rendered(panel) == 96


@pytest.mark.parametrize("published", [False, True])
def test_existing_or_new_denoise_is_used_without_manual_apply_and_explicit_original_wins(
        window, tmp_path, published):
    source = tmp_path / "来源.png"
    Image.new("RGB", (380, 220), (31, 32, 33)).save(source)
    external = tmp_path / "denoised" / "来源_denoised.tif"
    external.parent.mkdir()
    ctl = window._photo_edit
    if published:
        select(window, source)
    tifffile.imwrite(external, np.full((220, 380, 3), 160 * 257, np.uint16), photometric="rgb")
    _prepare_sidecar(source, external.with_suffix(".xmp"), 380, 220, camera_crop=(.02, .01, .97, .94))
    if published:
        window._on_denoised_output_ready(str(source), str(external))
    else:
        select(window, source)
    _wait_until(lambda: ctl.session().state.current.mode == "denoised")
    assert not ctl.session().dirty and not source.with_suffix(".xmp").exists()
    _curve(window)
    panel, preview = window.color_adjust_panel, window.preview_panel
    assert panel.input.currentText().startswith("降噪") and rendered(preview) == 160
    assert preview._raw_focus_crop_box == (.02, .01, .97, .94)
    panel.input.setCurrentIndex(panel.input.findData("original"))
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == 31)
    window._on_denoised_output_ready(str(source), str(external))
    assert ctl.session().state.active == "original"
    assert ctl.session().state.current.recipe.is_identity() and not preview._raw_focus_crop_box


def test_output_arriving_mid_drag_waits_until_release_and_inherits_the_last_curve(window, tmp_path):
    path = tmp_path / "降噪未完成.png"
    Image.new("RGB", (540, 360), (58, 61, 65)).save(path)
    select(window, path)
    ctl, preview = window._photo_edit, window.preview_panel
    slider = _curve(window).band_editors[1].slider
    slider.setSliderDown(True)
    slider.setValue(8)
    _wait_until(lambda: preview.canvas._curve_frame is not None)
    output = tmp_path / "成片.png"
    Image.new("RGB", (540, 360), (130, 121, 110)).save(output)
    _prepare_sidecar(path, output.with_suffix(".xmp"), 540, 360)
    window._on_denoised_output_ready(str(path), str(output))
    assert ctl.session().state.active == "original" and ctl._pending_denoise
    slider.setValue(17)
    slider.setSliderDown(False)
    recipe = ctl.session().state.current.recipe.validated()
    _wait_until(lambda: ctl.session().state.current.mode == "denoised" and preview._full_preview_loaded)
    assert not ctl._pending_denoise
    assert ctl.session().state.current.recipe == recipe
    assert rendered(preview) == _expected_red(ctl, (130, 121, 110))
    window.color_adjust_panel.undo_button.click()
    assert ctl.session().state.current.recipe != recipe
    assert ctl.session().state.inputs["original"].recipe == recipe


def test_pending_denoise_pp_and_brand_feed_the_same_curve_and_export(window, tmp_path, monkeypatch):
    from app_common.photo_edit.brand_luts import apply_brand_lut
    from SuperViewer.superviewer import sony_look_section as ui, sony_look_worker as worker
    from SuperViewer.superviewer.sony_pp import cube

    section, source, _ = _open(window, tmp_path, monkeypatch, choose=None)
    panel, ctl, preview = window.color_adjust_panel, window._photo_edit, window.preview_panel
    started, release = threading.Event(), threading.Event()
    pixels = np.full((48, 64, 3), [92, 122, 75], np.uint16) * 257
    predictions = []

    def denoised(raw, strengths, *args, **kwargs):
        predictions.append(strengths)
        started.set()
        assert release.wait(6)
        return pixels.copy()

    def render(raw, look, mode, external, folder, cancelled, **options):
        luma, chroma = options["strengths"]
        worker.render(raw, look, mode, folder, layers=options["layers"], stage_cache=options["stage_cache"],
                      luma_strength=luma, chroma_strength=chroma, brand_lut=options["brand_lut"],
                      keep_brand_base=True, write_proxy=False)
        return ui.read_look_preview(folder, cancelled, brand_strength=options["brand_strength"])

    weights = tmp_path / "测试模型"
    weights.touch()
    monkeypatch.setattr("image_denoise.models.resolve_model_path", lambda: weights)
    monkeypatch.setattr(worker, "_standard_raw_pixels", denoised)
    monkeypatch.setattr(ui, "render_look", render)
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    section.look.setCurrentIndex(section.look.findData(NO_LOOK))
    section.pp.choice.setCurrentIndex(section.pp.choice.findData("astia_a"))
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    _wait_until(started.is_set)
    try:
        assert panel.export_button.isEnabled() and not panel.auto_button.isEnabled()
        slider = _curve(window).band_editors[1].slider
        slider.setSliderDown(True)
        slider.setValue(9)
        _wait_until(lambda: preview.canvas._curve_frame is not None)
    finally:
        release.set()
    _wait_until(lambda: section._job is None and section.current_result() is not None)
    assert ctl.curve_preview.dragging and ctl.developed_input(source) is None
    assert not panel.export_button.isEnabled() and not panel.batch_export_button.isEnabled()
    slider.setValue(15)
    slider.setSliderDown(False)
    _wait_until(lambda: ctl.developed_input(source) is not None and preview._full_preview_loaded)
    assert section.preview_check.isChecked() and panel.export_button.isEnabled()
    assert predictions == [section._denoise_strengths()]
    # 用独立的 RGB16 计算验证顺序，防止快速进入调色时跳过尚未返回的 PP 或品牌 LUT。
    pp = apply_brand_lut(pixels, cube(section.pp.value.params))
    styled = apply_brand_lut(pp, "bird_n")
    rgba = np.array([[[*styled[0, 0], 65535]]], dtype=np.float32) / 65535
    expected = render_pixels(rgba, ctl.session().state.current.recipe)[0, 0, :3]
    assert rendered(preview) == round(expected[0] * 255)
    target = tmp_path / "降噪与外观再调色.tif"
    assert ctl.export(destination=str(target))
    _wait_until(lambda: not ctl._operations)
    np.testing.assert_allclose(tifffile.imread(target)[0, 0], expected * 65535, atol=2)

    _verify_final_exports(window, tmp_path, monkeypatch, source, pp, styled, predictions, denoised)


def _verify_final_exports(window, tmp_path, monkeypatch, source, pp, styled, predictions, denoised):
    # 关闭预览后改强度，单张与批量都要使用新值。批量的第二张须读取自己的底图。
    from SuperViewer.superviewer import sony_look_batch
    from SuperViewer.superviewer import sony_look_worker as worker

    panel, ctl, preview = window.color_adjust_panel, window._photo_edit, window.preview_panel
    section = panel.sony_looks

    other = tmp_path / "另一张.png"
    Image.new("RGB", (64, 48), (12, 34, 45)).save(other)
    other.with_suffix(".ARW").write_bytes(b"second raw")
    original = other.read_bytes()
    directory = tmp_path / "统一成片"
    panel.directory.setText(str(directory))
    section.preview_check.setChecked(False)
    section.brand_strength.spin.setValue(35)
    snapshot = ctl.session().snapshot()
    panel.export_button.click()
    _wait_until(lambda: not section.exporting, 10)
    assert preview.edit_before() and len(predictions) == 1
    [single] = directory.glob("*.tif")
    assert single.stem == source.stem + "_edited"
    assert not list(directory.glob("*.png"))
    np.testing.assert_allclose(tifffile.imread(single)[0, 0],
        _expected_toned_pixel(pp, styled, snapshot.current.recipe), atol=2)

    def run(action, folder, args, stop):
        assert action == "render" and not stop()
        assert worker.main([action, "--folder", str(folder), *map(str, args)]) == 0

    def per_photo(raw, strengths, *args, **kwargs):
        data = denoised(raw, strengths)
        if raw.stem == other.stem:
            data[..., 0] += 6000
        return data

    monkeypatch.setattr(worker, "_standard_raw_pixels", per_photo)
    monkeypatch.setattr(sony_look_batch, "_run", run)
    selected = [str(source), str(tmp_path / "缺少原片.ARW"), str(other), str(source)]
    monkeypatch.setattr(window._file_list, "selected_photo_paths", lambda: selected)
    panel.batch_export_button.click()
    selected.clear()
    section.brand_strength.spin.setValue(7)
    ctl.edit(Recipe())
    _wait_until(lambda: not window._denoise.busy, 15)
    assert window._denoise._counts == {"success": 2, "failed": 1}
    assert len(predictions) == 3 and other.read_bytes() == original and not other.with_suffix(".xmp").exists()
    batch = directory / (single.stem + "_2.tif")
    second = directory / "另一张_edited.tif"
    assert len(list(directory.glob("*.tif"))) == len(list(directory.glob("*.xmp"))) == 3
    np.testing.assert_array_equal(tifffile.imread(single), tifffile.imread(batch))
    assert not np.array_equal(tifffile.imread(single), tifffile.imread(second))
    for path, photo in ((single, source), (batch, source), (second, other)):
        baked = PhotoMetaDataXMP().read_json_field(str(path), BAKED_FIELD)
        assert baked["source"] == str(photo.resolve()) and baked["recipe"] == snapshot.current.recipe.to_dict()
        look = baked["input"]["development"]["look_recipe"]
        assert (look["mode"], look["brand"], look["strength"], look["fmt"]) == ("denoise", "bird_n", 35, "tiff")
        assert look["layers"]["pp"]["preset"] == "astia_a"
        assert RecipeStore().load(path).current.recipe.is_identity()


def _expected_toned_pixel(pp, styled, recipe):
    mixed = (pp[0, 0].astype(np.uint32) * 65 + styled[0, 0].astype(np.uint32) * 35 + 50) // 100
    rgba = np.array([[[*mixed, 65535]]], dtype=np.float32) / 65535
    return render_pixels(rgba, recipe)[0, 0, :3] * 65535


def test_footer_plain_photos_share_png8_settings_and_ask_once_per_batch(window, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog
    from app_common.image_output_paths import ImageOutputOptions
    from SuperViewer.superviewer import image_info_tab_color_adjust as ui

    panel = window.color_adjust_panel
    assert not panel.export_button.isEnabled() and not panel.batch_export_button.isEnabled()
    first, other = tmp_path / "甲.jpg", tmp_path / "乙.jpg"
    for path, red in ((first, 22), (other, 101)):
        Image.new("RGB", (32, 30), (red, 30, 70)).save(path)
    select(window, first)
    assert panel.export_button.isEnabled() and not panel.sony_looks.isVisible()
    window._photo_edit.edit(Recipe(steps=[AdjustmentStep("invert")]))
    destination = tmp_path / "批量目录"
    monkeypatch.setattr(ui, "current_output_options", lambda: ImageOutputOptions(output_mode="ask"))
    panel.refresh_output_options()
    panel.export_format.setCurrentIndex(panel.export_format.findData("png8"))
    paths, requests = [], []
    monkeypatch.setattr(window._file_list, "selected_photo_paths", lambda: paths)

    def choose(*args):
        requests.append(args)
        return "" if len(requests) == 1 else str(destination)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    panel.batch_export_button.click()
    assert not requests and "选择要导出的照片" in panel.status.text()
    paths.extend((str(first), str(other)))
    panel.batch_export_button.click()
    assert len(requests) == 1 and not window._denoise.busy and not destination.exists()
    QTest.keyClick(panel.batch_export_button, Qt.Key.Key_Space)
    _wait_until(lambda: not window._denoise.busy, 10)
    assert window._denoise._counts == {"success": 2} and len(requests) == 2
    for photo in (first, other):
        output = destination / (photo.stem + "_edited.png")
        assert output.read_bytes()[24] == 8 and output.with_suffix(".xmp").exists()
        with Image.open(photo) as original, Image.open(output) as exported:
            np.testing.assert_allclose(np.asarray(exported), 255 - np.asarray(original), atol=1)
    panel.directory.setText(str(destination))
    QTest.keyClick(panel.export_button, Qt.Key.Key_Space)
    _wait_until(lambda: not window._photo_edit._operations, 10)
    assert len(requests) == 2
    with Image.open(destination / "甲_edited.png") as batch, Image.open(destination / "甲_edited_2.png") as single:
        np.testing.assert_array_equal(np.asarray(batch), np.asarray(single))
    assert not other.with_suffix(".xmp").exists()


def test_camera_denoise_finishing_mid_drag_keeps_the_current_base_until_release(window, tmp_path, monkeypatch):
    from SuperViewer.superviewer import sony_look_section
    section, source, calls = _open(window, tmp_path, monkeypatch, choose=None)
    ctl, preview = window._photo_edit, window.preview_panel
    real = sony_look_section.render_look
    started, release = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(sony_look_section, "render_look", delayed)
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    section.look.setCurrentIndex(section.look.findData(NO_LOOK))
    _wait_until(started.is_set)
    try:
        slider = _curve(window).band_editors[1].slider
        slider.setSliderDown(True)
        slider.setValue(8)
        _wait_until(lambda: preview.canvas._curve_frame is not None)
        current = _center(preview.canvas)
    finally:
        release.set()
    _wait_until(lambda: section._job is None and section.current_result() is not None)
    assert ctl.curve_preview.dragging and ctl.developed_input(str(source)) is None
    assert _center(preview.canvas) == current
    slider.setValue(17)
    slider.setSliderDown(False)
    _wait_until(lambda: ctl.developed_input(str(source)) is not None and preview._full_preview_loaded)
    assert rendered(preview) == _expected_red(ctl, (85, 72, 52))
    assert "显影" in window.color_adjust_panel.input.currentText()
    assert len([c for c in calls if c[0] == "render"]) == 1
    window.color_adjust_panel.undo_button.click()
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == 85)


@pytest.mark.parametrize("branded", [False, True])
def test_export_records_only_unstyled_camera_denoise_for_future_discovery(window, tmp_path, monkeypatch, branded):
    from SuperViewer.superviewer import sony_look_section
    from image_denoise import preview as discovery
    section, source, _ = _open(window, tmp_path, monkeypatch, choose=None)
    raw = source.with_suffix(".ARW")
    output = tmp_path / "自定目录" / "导出的图.png"
    output.parent.mkdir()
    def export(*args, **kwargs):
        Image.new("RGB", (64, 48), (85, 72, 52)).save(output)
        _prepare_sidecar(raw, output.with_suffix(".xmp"), 64, 48)
        return output
    monkeypatch.setattr("SuperViewer.superviewer.photo_edit_export.export_look", export)
    section.preview_check.setChecked(False)
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    section.look.setCurrentIndex(section.look.findData(NO_LOOK))
    if branded:
        section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    with discovery._recent_lock:
        discovery._recent.pop(discovery._key(raw), None)
    history = window._denoise._preview_history.path
    assert history.is_relative_to(tmp_path)
    found = discovery.find_denoised_preview(raw, history_path=history, verified_only=True)
    if branded:
        assert found is None
    else:
        assert found and found.path == str(output)


@pytest.mark.parametrize("preview_enabled", [False, True])
def test_camera_raw_master_then_camera_adjustments_then_color_and_16bit_export(
        window, tmp_path, monkeypatch, preview_enabled):
    section, source, calls = _open(window, tmp_path, monkeypatch, choose=None)
    ctl = window._photo_edit
    if not preview_enabled:
        section.preview_check.setChecked(False)
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    section.look.setCurrentIndex(section.look.findData(NO_LOOK))
    if not preview_enabled:
        section.brand.setCurrentIndex(section.brand.findData("bird_n"))
        window.color_adjust_panel.export_button.click()
    _wait_until(lambda: not section._job and ctl.developed_input(str(source)) is not None)
    base = ctl.developed_input(str(source))
    assert base.size == (64, 48)
    form = _curve(window)
    assert rendered(window.preview_panel) == 85
    assert "显影" in window.color_adjust_panel.input.currentText()
    recipe = ctl.session().state.current.recipe.validated()
    recipe.camera["exposure"] = .5
    ctl.edit(recipe)
    _wait_until(lambda: window.preview_panel._full_preview_loaded)
    slider = form.band_editors[1].slider
    slider.setSliderDown(True)
    slider.setValue(14)
    _wait_until(lambda: window.preview_panel.canvas._curve_frame is not None)
    slider.setSliderDown(False)
    _wait_until(lambda: window.preview_panel._full_preview_loaded)
    snapshot = ctl.session().snapshot()
    expected = render_pixels(np.array([[[85/255, 72/255, 52/255, 1]]], np.float32), snapshot.current.recipe)
    assert rendered(window.preview_panel) == round(expected[0, 0, 0] * 255)
    assert len([c for c in calls if c[0] == "render"]) == 1
    target = tmp_path / "调色成片.tif"
    assert ctl.export(destination=str(target))
    _wait_until(lambda: not ctl._operations)
    assert target.is_file()
    np.testing.assert_allclose(tifffile.imread(target)[0, 0], expected[0, 0, :3] * 65535, atol=2)
    baked = PhotoMetaDataXMP().read_json_field(str(target), BAKED_FIELD)
    assert baked["input"]["mode"] == "camera-raw"
    assert baked["recipe"] == snapshot.current.recipe.to_dict()
    assert RecipeStore().load(target).current.recipe.is_identity()
    assert not any(str(base.workspace.name) in p.read_text("utf-8") for p in tmp_path.glob("*.xmp"))


def test_applied_look_is_under_color_steps_in_both_directions(window, tmp_path, monkeypatch):
    section, source, calls = _open(window, tmp_path, monkeypatch)
    ctl, preview = window._photo_edit, window.preview_panel
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == 148)
    slider = _curve(window).band_editors[1].slider
    assert rendered(preview) == 148
    slider.setSliderDown(True)
    slider.setValue(12)
    ctl.flush()
    assert not ctl._saving
    slider.setSliderDown(False)
    _wait_until(lambda: preview._full_preview_loaded)
    assert rendered(preview) > 148
    current = ctl.session().state.current.recipe.validated()
    assert window.image_info_tabs.currentWidget() is window.color_adjust_panel
    section.lut_group.set_expanded(True)
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    expected = _expected_red(ctl, (96, 72, 52))
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == expected)
    section.preview_check.click()
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == 32)
    section.preview_check.click()
    _wait_until(lambda: preview._full_preview_loaded and rendered(preview) == expected)
    assert ctl.session().state.current.recipe == current
    assert len([c for c in calls if c[0] == "render"]) == 2
    panel = window.color_adjust_panel
    panel.input.setCurrentIndex(panel.input.findData("original"))
    _wait_until(lambda: preview._full_preview_loaded)
    assert ctl.developed_input(source) is None
    assert rendered(preview) == _expected_red(ctl, (32, 60, 12))
