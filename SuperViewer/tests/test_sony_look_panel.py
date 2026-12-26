"""调色页显影与外观、活动视口和页内导出的联动回归。"""
import threading
import json
from pathlib import Path
import weakref

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog, QStyle, QStyleOptionComboBox, QWidget

from app_common.photo_edit.brand_luts import XT5_LUTS, apply_brand_lut, brand_lut_path
from SuperViewer.superviewer.sony_style_catalog import effect_labels
from app_common.photo_edit.local_luts import local_lut_labels
from SuperViewer.superviewer import sony_look_section as ui, sony_look_task as task
from SuperViewer.superviewer.sony_look_worker import fingerprint
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until


def _open(window, tmp_path, monkeypatch, *, shot="Standard", choose="FL", as_shot=False):
    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    photo = tmp_path / "机内外观.png"
    Image.new("RGB", (64, 48), (32, 60, 12)).save(photo)
    raw = photo.with_suffix(".ARW")
    raw.write_bytes(b"raw")
    calls = []

    def choices(photo, hint, folder, cancelled):
        calls.append("catalogue")
        return dict(raw=raw, external=photo, shot=shot, looks={"Standard": "ST", "FL": "FL"},
                    adobe="Adobe AI 降噪缓存", as_shot=as_shot, local_luts=local_lut_labels())

    def render(raw, look, mode, external, folder, cancelled, *, stage_cache, strengths=None,
               detail_preset=False, sharpen=None, brand_lut="", brand_strength=100, reuse_base=None, **kwargs):
        calls.append(("render", raw, look, mode, external, strengths, detail_preset, brand_lut))
        paths = [raw, external] if external is not None else [raw]
        assert stage_cache.is_dir()
        red = 191 if detail_preset else 148 if look == "FL" else 85
        if sharpen is not None:
            red = 151 + sharpen
        pixels = np.full((48, 64, 3), [red, 72, 52], np.uint16) * 257
        if brand_lut and brand_strength:
            np.save(folder / "brand-base.npy", pixels)
            if brand_lut.startswith("effect-"):
                from SuperViewer.superviewer.sony_look_worker import _apply_layer
                pixels = _apply_layer(pixels, brand_lut, 100, False, cancelled)
            elif brand_lut in XT5_LUTS or brand_lut.startswith(("local-", "x100vi-")):
                pixels = apply_brand_lut(pixels, brand_lut)
            else:
                red_values = {"bird_n": 96, "land_f": 173, "fuji-pro400h": 194, "fuji-astia-100f": 182}
                pixels[..., 0] = red_values[brand_lut] * 257
        np.save(folder / "pixels.npy", pixels)
        (folder / "result.json").write_text(json.dumps(dict(inputs=fingerprint(paths), width=64, height=48,
                                                            detail="", brand_base=bool(brand_lut and brand_strength),
                                                            brand_lut_strength=100 if brand_strength else 0)))
        return task.read_look_preview(folder, cancelled, brand_strength=brand_strength)

    def export(raw, label, mode, fmt, directory, folder, cancelled, *, brand_lut="", brand_strength=100):
        assert folder.is_dir()
        calls.append(("export", label, mode, fmt, directory, brand_lut, brand_strength))
        return raw.with_name(raw.stem + "_FL.png")

    monkeypatch.setattr(ui, "read_choices", choices)
    monkeypatch.setattr(ui, "render_look", render)
    monkeypatch.setattr("SuperViewer.superviewer.photo_edit_export.export_look", export)
    for method in ("getSaveFileName", "getOpenFileName", "getExistingDirectory"):
        monkeypatch.setattr(QFileDialog, method, lambda *args: (_ for _ in ()).throw(AssertionError("unexpected picker")))
    window.show()
    window._on_file_selected_from_list(str(photo))
    window.image_info_tabs.setCurrentWidget(window.color_adjust_panel)
    section = window.color_adjust_panel.sony_looks
    _wait_until(lambda: section.look.count() == 2 and section._job is None and window._photo_edit.session() is not None)
    if choose:
        section.look.setCurrentIndex(section.look.findData(choose))
    return section, photo, calls


def test_as_shot_off_selects_a_real_table_and_brand_alone_updates_canvas(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch, shot=None, choose=None)
    assert section.look.currentData() == "Standard" and section.look.currentText() == "ST"
    assert section.look.itemText(section.look.findData("FL")) == "FL"
    section.brand.setCurrentIndex(section.brand.findData("fuji-astia-100f"))
    preview = window.preview_panel
    _wait_until(lambda: "Astia 100F" in preview._preview_note)
    assert preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 182
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1] == ("export", "ST", "external", "tiff", str(tmp_path / "edited"), "fuji-astia-100f", 100)


def test_embedded_camera_look_is_a_separate_raw_choice(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch, shot=None, as_shot=True)
    assert section.look.findData(ui.AS_SHOT) == -1
    section.mode.setCurrentIndex(section.mode.findData("raw"))
    assert section.look.currentData() == "FL"
    section.look.setCurrentIndex(section.look.findData(ui.AS_SHOT))
    assert section.look.currentText() == "按拍摄时"
    _wait_until(lambda: "按拍摄时" in window.preview_panel._preview_note)
    section.brand.setCurrentIndex(section.brand.findData("fuji-astia-100f"))
    section.brand_strength.spin.setValue(35)
    _wait_until(lambda: "35%" in window.preview_panel._preview_note)
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1] == ("export", ui.AS_SHOT, "raw", "tiff", str(tmp_path / "edited"), "fuji-astia-100f", 35)
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    assert section.look.findData(ui.AS_SHOT) == -1 and section.look.currentData() == "FL"


@pytest.mark.parametrize(("key", "label", "red"), [
    ("land_f", "富士 Velvia", 173),
    ("fuji-pro400h", "富士 Pro 400H", 194),
    ("fuji-astia-100f", "富士 Astia 100F", 182),
    ("x100vi-reala-ace", "X100VI · REALA ACE", 226),
])
def test_brand_lut_preview_switch_and_export_while_viewing_original(window, tmp_path, monkeypatch, key, label, red):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    preview = window.preview_panel
    combo = section.brand
    heading = combo.findText("富士胶片模拟")
    assert heading == combo.findData("x100vi-reala-ace") - 1 and heading > 0
    assert not combo.model().item(heading).isEnabled() and combo.itemData(heading) is None
    filters = combo.findText("内置滤镜")
    assert filters > heading and not combo.model().item(filters).isEnabled()
    assert [combo.itemData(i) for i in range(combo.count()) if i not in (heading, filters)] == [
        "", *(lut for lut in ui.BRAND_LUTS if lut not in XT5_LUTS), *effect_labels()]
    assert not section.brand_strength.isEnabled() and section.brand_strength.value() == 100
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    _wait_until(lambda: "尼康 Standard" in preview._preview_note)
    assert preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 96
    section.brand.setCurrentIndex(section.brand.findData(key))
    _wait_until(lambda: label in preview._preview_note)
    assert preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == red
    section.preview_check.click()
    section.brand_strength.spin.setValue(35)
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1] == ("export", "FL", "external", "tiff", str(tmp_path / "edited"), key, 35)
    assert preview.edit_before() and preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 32
    section.set_target(photo, "B")
    _wait_until(lambda: section.raw is not None)
    assert section.brand.currentData() == "" and section.brand_strength.value() == 100
    section.set_target(photo, "")
    _wait_until(lambda: section.raw is not None)
    assert section.brand.currentData() == key and not section.preview_check.isChecked()
    assert section.brand_strength.value() == 35


def test_narrow_color_panel_fits_portrait_name_at_large_font(window, tmp_path, monkeypatch):
    section, _, _ = _open(window, tmp_path, monkeypatch)
    section.preview_check.setChecked(False)
    combo = section.brand
    combo.setCurrentIndex(combo.findData("fuji-astia-100f"))
    font = QFont(section.font())
    font.setPointSize(17)
    for widget in (section, *section.findChildren(QWidget)):
        widget.setFont(font)
    section.setFixedWidth(combo.sizeHint().width() + 40)
    section.pp.group.set_expanded(True)
    QApplication.processEvents()
    summary = section.pp.summary
    assert summary.isVisible() and summary.height() >= summary.heightForWidth(summary.width())
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    edit_field = combo.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
    assert edit_field.width() >= combo.fontMetrics().horizontalAdvance(combo.currentText())
    section.detail_check.click()
    section.preview_check.setChecked(False)
    for style in (ui.PRESET_ID, ui.ADAPTIVE_ID):
        selector = section.detail_style
        selector.setCurrentIndex(selector.findData(style))
        QApplication.processEvents()
        selector.initStyleOption(option)
        field = selector.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, selector)
        assert field.width() >= selector.fontMetrics().horizontalAdvance(selector.currentText())
        assert selector.geometry().right() < section.denoise_group.body.width()
    section.extra.more.click()
    section.denoise_group.set_expanded(False)
    QApplication.processEvents()
    assert section.extra.switches.rect().contains(section.import_button.geometry())
    assert not section.isAncestorOf(window.color_adjust_panel.export_button)


def test_import_once_previews_and_exports_at_selected_strength(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    source = tmp_path / "我的人像.CUBE"
    source.write_bytes(brand_lut_path("fuji-pro400h").read_bytes())
    selection = iter(("", str(source), str(source), str(tmp_path / "损坏.cube")))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (next(selection), ""))
    section.import_button.click()
    assert section._import_job is None and section.brand.currentData() == ""
    section.import_button.click()
    _wait_until(lambda: "本地 · 我的人像" in window.preview_panel._preview_note, timeout=12)
    key = section.brand.currentData()
    assert key.startswith("local-") and section.brand.currentText() == "本地 · 我的人像"
    count = section.brand.count()
    section.import_button.click()
    _wait_until(lambda: section._import_job is None, timeout=12)
    assert section.brand.count() == count and section.brand.currentData() == key
    source.unlink()
    section.brand_strength.spin.setValue(35)
    _wait_until(lambda: "35%" in window.preview_panel._preview_note)
    base = np.array([[[148, 72, 52]]], dtype=np.uint16) * 257
    full = apply_brand_lut(base, "fuji-pro400h").astype(np.uint32)
    expected = ((65 * base.astype(np.uint32) + 35 * full + 50) // 100) >> 8
    pixel = window.preview_panel.canvas._source_pixmap.toImage().pixelColor(5, 5)
    assert pixel.getRgb()[:3] == tuple(expected[0,0])
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1] == ("export", "FL", "external", "tiff", str(tmp_path / "edited"), key, 35)
    (tmp_path / "损坏.cube").write_text("LUT_3D_SIZE 2\n", encoding="utf-8")
    section.import_button.click()
    _wait_until(lambda: section.status.text().startswith("LUT 导入失败"), timeout=12)
    assert section.brand.count() == count and section.brand.currentData() == key
    assert section.brand_strength.value() == 35
    section.set_target(photo, "B")
    _wait_until(lambda: section.raw is not None)
    assert section.brand.currentData() == "" and section.brand.findData(key) >= 0
    section.set_target(photo, "")
    _wait_until(lambda: section.raw is not None)
    assert section.brand.currentData() == key and section.brand_strength.value() == 35


@pytest.mark.parametrize("action", ["viewport", "reselect"])
def test_import_finishing_after_switch_respects_last_selection(window, tmp_path, monkeypatch, action):
    section, photo, _ = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    key = "local-" + "a" * 64

    def delayed_import(path, cancelled):
        started.set()
        assert release.wait(5)
        return key, {key: "本地 · 人像"}, {}

    monkeypatch.setattr(ui, "import_look_lut", delayed_import)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: ("人像.cube", ""))
    section.import_button.click()
    try:
        _wait_until(started.is_set)
        assert not window.color_adjust_panel.export_button.isEnabled()
        if action == "viewport":
            section.set_target(photo, "B")
        else:
            section.brand.setCurrentIndex(section.brand.findData("bird_n"))
            section.brand.setCurrentIndex(section.brand.findData(""))
    finally:
        release.set()
    _wait_until(lambda: section._import_job is None and section.raw is not None)
    assert section.brand.currentData() == "" and section.brand.findData(key) >= 0


def test_failed_brand_clears_previous_preview_and_can_retry_same_choice(window, tmp_path, monkeypatch):
    section, photo, _ = _open(window, tmp_path, monkeypatch)
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    _wait_until(lambda: "100%" in window.preview_panel._preview_note)
    originals = []
    section.original_requested.connect(originals.append)
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise ValueError("色表损坏")
        patch.setattr(ui, "render_look", fail)
        section.brand.setCurrentIndex(section.brand.findData("land_f"))
        _wait_until(lambda: "色表损坏" in section.status.text())
    assert originals == [str(photo)]
    section.brand.activated.emit(section.brand.currentIndex())
    _wait_until(lambda: section._selection() in section._results)
    assert window.preview_panel.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 173


def test_zero_strength_reuses_base_then_builds_endpoints_once(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    render = ui.render_look
    used = []

    def record(*args, **kwargs):
        used.append((kwargs["brand_strength"], kwargs["reuse_base"]))
        return render(*args, **kwargs)

    monkeypatch.setattr(ui, "render_look", record)
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    section.brand_strength.spin.setValue(0)
    _wait_until(lambda: " · 0%" in window.preview_panel._preview_note)
    result = section._results[section._selection()]
    assert result.base_only
    section.brand.setCurrentIndex(section.brand.findData("land_f"))
    _wait_until(lambda: section._selection() in section._results)
    assert used[-1] == (0, Path(result.workspace.name))
    zero = section._results[section._selection()]
    section.brand_strength.spin.setValue(35)
    _wait_until(lambda: "35%" in window.preview_panel._preview_note)
    assert used[-1] == (35, Path(zero.workspace.name))
    section.brand_strength.spin.setValue(0)
    _wait_until(lambda: " · 0%" in window.preview_panel._preview_note)
    section.brand_strength.spin.setValue(75)
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1][-2:] == ("land_f", 75)
    assert [amount for amount, _ in used] == [0, 0, 35]


def test_export_after_input_change_refreshes_the_displayed_brand(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    shown = []
    section.applied.connect(lambda _source, label, _image, percent: shown.append((label, percent)))
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    section.brand_strength.spin.setValue(40)
    _wait_until(lambda: shown == [("bird_n", 40)])
    photo.with_suffix(".ARW").write_bytes(b"new raw")
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert shown == [("bird_n", 40), ("bird_n", 40)]
    assert calls[-1][-2:] == ("bird_n", 40)
    assert sum(call[0] == "render" for call in calls) == 2


def test_default_export_name_uses_a_portable_version_of_the_local_lut_name(tmp_path, monkeypatch):
    key = "local-" + "a" * 64
    (tmp_path / "result.json").write_text(json.dumps({"brand_lut_name": "人像:光/影?"}), encoding="utf-8")
    monkeypatch.setattr(task, "_run", lambda *args: None)
    path = task.export_look(tmp_path / "原片.ARW", "ST", "raw", "png", "", tmp_path, lambda: False,
                            brand_lut=key, brand_strength=35)
    assert path.name == "原片_ST_人像_光_影_35pct.png"


def test_png8_uses_the_current_master_and_passes_bit_depth_to_worker(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    assert section.format.currentData() == "tiff"
    section.format.setCurrentIndex(section.format.findData("png"))
    section.detail_check.click()
    _wait_until(lambda: section._selection() in section._results and section._job is None)
    renders = len(calls)
    QTest.keyClick(section.format, Qt.Key.Key_Down)
    assert section.format.currentData() == "png8"
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert len(calls) == renders + 1
    assert calls[-1][:4] == ("export", ui.ADAPTIVE_ID, "denoise", "png8")

    command = []
    monkeypatch.setattr(task, "_run", lambda action, folder, args, cancelled: command.extend(args))
    # _open 用替身记录面板请求，这里单独验证实际的工作进程参数。
    path = task.export_look(photo, ui.ADAPTIVE_ID, "denoise", "png8", "", tmp_path, lambda: False,
                            brand_lut="bird_n", brand_strength=37)
    assert path.suffix == ".png"
    assert command == ["--brand-strength", 37, "--png-8bit", "--destination", str(path)]


def test_drag_updates_canvas_while_down_then_exports_final_strength(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    preview = window.preview_panel
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    _wait_until(lambda: "100%" in preview._preview_note)
    slider = section.brand_strength.slider
    slider.setFocus()
    QTest.keyClick(slider, Qt.Key.Key_Home)
    _wait_until(lambda: " · 0%" in preview._preview_note)
    assert preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 148
    started, release = threading.Event(), threading.Event()
    amounts = []
    def blend(folder, cancelled, *, brand_strength):
        amounts.append(brand_strength)
        if brand_strength == 20:
            started.set()
            assert release.wait(4)
        return task.read_look_preview(folder, cancelled, brand_strength=brand_strength)
    monkeypatch.setattr(ui, "read_look_preview", blend)
    shown = []
    section.applied.connect(lambda _path, _label, _frame, percent: shown.append(percent))
    slider.setSliderDown(True)
    try:
        slider.setValue(20)
        _wait_until(started.is_set)
        for value in (25, 35, 45):
            slider.setValue(value)
    finally:
        release.set()
    _wait_until(lambda: "45%" in preview._preview_note)
    assert slider.isSliderDown() and shown == [20, 45] and amounts == [20, 45]
    expected = ((148 * 55 + 96 * 45) * 257 + 50) // 100 >> 8
    assert preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == expected
    slider.setValue(80)
    slider.setValue(60)
    slider.setSliderDown(False)
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert shown[-1] == 60 and 80 not in shown and "60%" in preview._preview_note
    assert calls[-1][-2:] == ("bird_n", 60)
    assert sum(call[0] == "render" for call in calls) == 1


def test_switch_photo_during_blend_releases_mapped_files_before_cleanup(window, tmp_path, monkeypatch):
    section, _, _ = _open(window, tmp_path, monkeypatch)
    section.brand.setCurrentIndex(section.brand.findData("bird_n"))
    _wait_until(lambda: "100%" in window.preview_panel._preview_note)
    workspace = section._results[section._selection()].workspace
    cleanup = workspace.cleanup
    started, release = threading.Event(), threading.Event()
    mapping, closed_at_cleanup = [], []
    def blend(folder, cancelled, *, brand_strength):
        endpoint = np.load(folder / "brand-base.npy", mmap_mode="r")
        mapping.append(weakref.ref(endpoint))
        started.set()
        assert release.wait(4)
        assert cancelled()
        raise ui.ImageProcessingCancelled("切图")
    def observe_cleanup():
        closed_at_cleanup.append(mapping[0]() is None)
        cleanup()
    monkeypatch.setattr(ui, "read_look_preview", blend)
    monkeypatch.setattr(workspace, "cleanup", observe_cleanup)
    section.brand_strength.spin.setValue(45)
    _wait_until(started.is_set)
    try:
        other = tmp_path / "下一张.jpg"
        Image.new("RGB", (40, 30)).save(other)
        window._on_file_selected_from_list(str(other))
    finally:
        release.set()
    _wait_until(lambda: section._job is None)
    assert closed_at_cleanup == [True] and not Path(workspace.name).exists()
    assert not section.isVisible() and not section._results


def test_inline_apply_before_export_and_change_of_mode(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    preview = window.preview_panel
    assert section.isVisible() and section.window() is window
    assert section.raw_field.text() == str(photo.with_suffix(".ARW"))
    assert section.mode.currentData() == "external"
    for group in (section.denoise_group, section.lut_group):
        assert group.is_expanded()
        group.header_button.setFocus()
        for _ in range(2):
            QTest.keyClick(group.header_button, Qt.Key.Key_Space)
            assert not group.is_expanded()
            QTest.keyClick(group.header_button, Qt.Key.Key_Space)
            assert group.is_expanded()
    assert section.look.currentData() == "FL" and calls == ["catalogue"]
    _wait_until(lambda: preview.preview_source_mode() == "edited" and preview._full_preview_loaded)
    assert "索尼外观 FL" in preview._preview_note
    def red():
        return preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red()
    assert red() == 148 and preview.get_preview_image_size() == (64, 48)
    section.preview_check.setFocus()
    QTest.keyClick(section.preview_check, Qt.Key.Key_Space)
    _wait_until(lambda: preview._full_preview_loaded and red() == 32)
    assert not section.preview_check.isChecked()
    preview.set_edit_before(False)
    _wait_until(lambda: preview._full_preview_loaded and red() == 148)
    assert section.preview_check.isChecked()
    section.preview_check.click()
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section._job is None)
    assert [c[0] for c in calls[1:]] == ["render", "export"]
    assert preview.edit_before() and red() == 32
    section.mode.setCurrentIndex(section.mode.findData("acr"))
    assert window.color_adjust_panel.export_button.isEnabled()
    section.format.setCurrentIndex(section.format.findData("jpeg"))
    window.color_adjust_panel.directory.setText(str(tmp_path))
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-2][2:4] == ("FL", "acr")
    assert calls[-1] == ("export", "FL", "acr", "jpeg", str(tmp_path), "", 100)
    assert preview.edit_before() and red() == 32
    section.preview_check.click()
    assert red() == 148 and calls[-1][0] == "export"
    assert QApplication.activeModalWidget() is None
    # 常规编辑接管同一视口后，不应再显示上一次 Sony 成片。
    window.color_adjust_panel.editing_started.emit(str(photo))
    _wait_until(lambda: preview not in window._photo_edit_preview._sony_looks)


def test_late_apply_cannot_land_on_another_photo_or_side(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(QColor("red"))
        return image, ""
    monkeypatch.setattr(ui, "render_look", slow)
    window.ab_preview.enabled.setChecked(True)
    _wait_until(lambda: section._job is None and section.look.count() == 2)
    section.look.setCurrentIndex(1 - section.look.currentIndex())
    _wait_until(started.is_set)
    window.ab_preview.activate("a")
    release.set()
    _wait_until(lambda: section._job is None and section.look.count() == 2)
    assert not window._photo_edit_preview._sony_looks
    other = tmp_path / "另一张.jpg"
    Image.new("RGB", (40, 30)).save(other)
    window._on_file_selected_from_list(str(other))
    assert not section.isVisible() and not section._results


def test_cancelled_direct_export_does_not_publish(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return QImage(4, 3, QImage.Format.Format_RGB32), ""
    monkeypatch.setattr(ui, "render_look", slow)
    window.color_adjust_panel.export_button.click()
    _wait_until(started.is_set)
    section.denoise_group.set_expanded(False)
    section.lut_group.set_expanded(False)
    assert not section.cancel_button.isVisible()
    assert window.color_adjust_panel.export_button.text() == "取消导出"
    assert not window.color_adjust_panel.batch_export_button.isEnabled()
    window.color_adjust_panel.export_button.click()
    release.set()
    _wait_until(lambda: section._job is None)
    assert calls == ["catalogue"] and not section._results
    assert section.status.text() == "已取消"


def test_latest_selection_only_and_original_while_running(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    rendered = ui.render_look
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return rendered(*args, **kwargs)
    monkeypatch.setattr(ui, "render_look", slow)
    accepted = []
    section.applied.connect(lambda path, label, image: accepted.append(label))
    section.look.setCurrentIndex(0)
    section.look.setCurrentIndex(1)
    _wait_until(started.is_set)
    panel = window.color_adjust_panel
    assert not panel.auto_button.isEnabled() and panel.export_button.isEnabled()
    assert section.look.isEnabled() and section.mode.isEnabled()
    section.look.setCurrentIndex(0)
    section.preview_check.click()
    release.set()
    _wait_until(lambda: section._job is None)
    _wait_until(lambda: panel.auto_button.isEnabled() and panel.export_button.isEnabled())
    assert accepted == [] and window.preview_panel.edit_before()
    assert [call[2] for call in calls[1:]] == ["FL"]
    section.preview_check.click()
    _wait_until(lambda: accepted == ["ST"])
    section.look.setCurrentIndex(1)
    assert accepted == ["ST", "FL"]   # 返回已完成外观时同步切换。
    assert [call[2] for call in calls[1:]] == ["FL", "Standard"]
    section.raw.write_bytes(b"changed RAW")
    section.look.setCurrentIndex(0)
    _wait_until(lambda: accepted == ["ST", "FL", "ST"])
    assert calls[-1][2] == "Standard" and len(calls) == 4


def test_export_during_automatic_render_uses_one_master(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    rendered = ui.render_look
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return rendered(*args, **kwargs)
    monkeypatch.setattr(ui, "render_look", slow)
    _wait_until(started.is_set)
    window.color_adjust_panel.export_button.click()
    assert not section.look.isEnabled()
    section.preview_check.click()
    release.set()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert [call[0] for call in calls[1:]] == ["render", "export"]
    assert window.preview_panel.edit_before() and section.look.isEnabled()


def test_denoise_slider_preview_export_and_viewport_restore(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    section.detail_check.click()
    _wait_until(lambda: section._job is None and section._selection() in section._results)
    for editor, value in ((section.luma, 60), (section.chroma, 98)):
        assert editor.slider.value() == editor.spin.value() == value
        assert editor.spin.suffix() == "%" and editor.spin.decimals() == 0
        assert editor.slider.width() >= 100
    start = len(calls)
    section.luma.slider.setSliderDown(True)
    for level in (56, 54, 57):
        section.luma.slider.setValue(level)
    section.luma.slider.setSliderDown(False)
    assert section.detail_check.isChecked() and section.luma.spin.value() == 57
    assert section._selection().sharpen == 40
    QTest.keyClick(section.chroma.slider, Qt.Key.Key_Right)
    assert section.chroma.spin.value() == 99
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert [c[0] for c in calls[start:]] == ["render", "export"]
    assert calls[-2][5:7] == ((57, 99), True)
    assert all(type(v) is int for v in calls[-2][5])
    section.set_target(photo, "B")
    _wait_until(lambda: section.raw is not None)
    section.set_target(photo, "")
    _wait_until(lambda: section.raw is not None)
    assert section.luma.slider.value() == section.luma.spin.value() == 57
    assert section.chroma.slider.value() == section.chroma.spin.value() == 99


def test_denoise_patch_never_leaves_a_rectangle_around_focus(window, tmp_path, monkeypatch):
    section, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    canvas = window.preview_panel.canvas
    render = ui.render_look
    release = threading.Event()
    callbacks = []

    def slow(*args, partial_ready, **kwargs):
        callbacks.append(partial_ready)
        assert release.wait(10)
        return render(*args, **kwargs)

    monkeypatch.setattr(ui, "render_look", slow)
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    section.look.setCurrentIndex(section.look.findData(ui.NO_LOOK))
    try:
        _wait_until(lambda: callbacks)
        canvas.fit_to_window()
        canvas.set_show_focus_box(True)
        canvas.set_focus_box((.46, .45, .54, .55))
        before = canvas.grab().toImage()
        original = canvas.render_source_pixmap_with_overlays().toImage()
        # 模拟机内预览与标准 RAW 显影亮度不同，局部裁片位于对焦点附近。
        patch = QImage(1536, 1120, QImage.Format.Format_RGB888)
        patch.fill(QColor(17, 17, 17))
        callbacks[0]((patch, (832, 640, 2368, 1760), (3200, 2400)))
        assert canvas.grab().toImage() == before
        assert "已显示局部" not in section.status.text()

        # 放大后仍能提前查看细节；平移使裁片边缘露出时，应整幅退回上一帧。
        canvas.apply_viewport_state((8., (.5, .5)))
        zoomed = canvas.grab().toImage()
        assert zoomed.pixelColor(zoomed.rect().center()) == patch.pixelColor(0, 0)
        assert canvas.render_source_pixmap_with_overlays().toImage() == original
        canvas.apply_viewport_state((8., (.74, .5)))
        panned = canvas.grab().toImage()
        assert panned.pixelColor(panned.width() // 4, panned.height() // 2) == original.pixelColor(0, 0)
    finally:
        release.set()
    _wait_until(lambda: "内置降噪" in window.preview_panel._preview_note)
    assert canvas.look_overlay is None


def test_denoise_only_controls_preview_export_and_cache(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    previous_look = section.look.currentData()
    assert not section.luma.isVisible() and section.look.findData(ui.NO_LOOK) == -1
    section.mode.setCurrentIndex(section.mode.findData("denoise"))
    section.look.setCurrentIndex(section.look.findData(ui.NO_LOOK))
    section.luma.slider.setValue(60)
    section.chroma.spin.setValue(98)
    assert section.luma.spin.value() == 60 and section.chroma.slider.value() == 98
    _wait_until(lambda: "内置降噪" in window.preview_panel._preview_note)
    assert calls[-1][2:] == (ui.NO_LOOK, "denoise", None, (60, 98), False, "")
    assert section.luma.isVisible() and section.chroma.isVisible()
    assert window.color_adjust_panel.export_button.text() == "单张导出"
    section.chroma.slider.setValue(60)
    _wait_until(lambda: section._job is None and section._selection() in section._results)
    assert calls[-1][5:] == ((60, 60), False, "")
    render_count = len(calls)
    section.chroma.spin.setValue(98)
    assert len(calls) == render_count and section._selection() in section._results
    section.preview_check.click()
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1][0:3] == ("export", ui.NO_LOOK, "denoise")
    section.mode.setCurrentIndex(section.mode.findData("raw"))
    assert not section.chroma.isVisible() and section.look.currentData() == previous_look
    assert section.look.findData(ui.NO_LOOK) == -1


@pytest.mark.parametrize("style", [ui.PRESET_ID, ui.ADAPTIVE_ID])
def test_detail_preset_switches_main_canvas_and_exports_selected_master(window, tmp_path, monkeypatch, style):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    preview = window.preview_panel
    section.preview_check.setChecked(False)
    assert not section.detail_check.isChecked()
    section.detail_check.setFocus()
    QTest.keyClick(section.detail_check, Qt.Key.Key_Space)
    assert section.detail_style.currentData() == ui.ADAPTIVE_ID
    section.detail_style.setCurrentIndex(section.detail_style.findData(style))
    assert section.sharpen.isVisible() == (style == ui.ADAPTIVE_ID)
    assert section._selection().strengths == (60, 98)
    assert section.mode.currentData() == "denoise" and section.look.currentData() == ui.NO_LOOK
    assert section.preview_check.isChecked()
    _wait_until(lambda: "细节增强" in preview._preview_note)
    def red():
        return preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red()
    assert red() == 191
    section.detail_check.click()
    _wait_until(lambda: red() == 85)
    assert "内置降噪" in preview._preview_note and "细节增强" not in preview._preview_note
    assert section._selection().strengths == (60, 98)
    renders = [c for c in calls if c[0] == "render"]
    assert [c[6] for c in renders] == [True, False]
    section.detail_check.click()
    assert red() == 191 and len([c for c in calls if c[0] == "render"]) == 2
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1][1] == style
    section.chroma.slider.setValue(80)
    assert section.detail_check.isChecked() == (style == ui.ADAPTIVE_ID)
    assert section._selection().strengths == (60, 80)
    assert QApplication.activeModalWidget() is None


def test_adaptive_strength_switches_pixels_restores_and_exports_current_master(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    section.detail_check.click()
    assert section._selection().sharpen == 40
    QTest.keyClick(section.sharpen.slider, Qt.Key.Key_Right)
    assert section._selection().sharpen == 41
    selection = section._selection()
    section.denoise_group.set_expanded(False)
    section.denoise_group.set_expanded(True)
    assert section._selection() == selection
    for value in (0, 52, 0):
        section.sharpen.spin.setValue(value)
        _wait_until(lambda: section._selection() in section._results and section._job is None)
        assert window.preview_panel.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 151 + value
    section.set_target(photo, "B")
    _wait_until(lambda: section.raw is not None)
    assert not section.detail_check.isChecked() and section.sharpen.value() == 40
    section.set_target(photo, "")
    _wait_until(lambda: section.raw is not None)
    assert section._selection().sharpen == 0
    window.color_adjust_panel.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1][1] == ui.ADAPTIVE_ID
    section.detail_style.setCurrentIndex(section.detail_style.findData(ui.PRESET_ID))
    assert section._selection().sharpen is None and not section.sharpen.isVisible()
    _wait_until(lambda: "经典细节增强" in window.preview_panel._preview_note)


def test_export_while_switching_detail_does_not_use_previous_master(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    render = ui.render_look
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return render(*args, **kwargs)
    monkeypatch.setattr(ui, "render_look", slow)
    section.detail_check.click()
    _wait_until(started.is_set)
    section.detail_check.click()
    window.color_adjust_panel.export_button.click()
    release.set()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-1][1] == ui.NO_LOOK
    assert [c[6] for c in calls if c[0] == "render"] == [True, False]
    assert window.preview_panel.canvas._source_pixmap.toImage().pixelColor(5, 5).red() == 85


def test_detail_preset_is_scoped_to_viewport_and_current_photo(window, tmp_path, monkeypatch):
    section, photo, _ = _open(window, tmp_path, monkeypatch)
    section.detail_check.click()
    _wait_until(lambda: section._selection() in section._results)
    section.preview_check.click()
    section.set_target(photo, "B")
    _wait_until(lambda: section.raw is not None)
    assert not section.detail_check.isChecked()
    assert section.preview_check.isChecked()
    section.set_target(photo, "")
    _wait_until(lambda: section.raw is not None)
    assert not section.preview_check.isChecked()
    assert section.detail_check.isChecked() and section._selection().strengths == (60, 98)
    assert section._selection().look == ui.NO_LOOK
    section.set_target(tmp_path / "另一张.ARW", "")
    assert not section.detail_check.isChecked()


def test_return_to_viewport_finishes_interrupted_detail_preview(window, tmp_path, monkeypatch):
    section, photo, _ = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    render = ui.render_look
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return render(*args, **kwargs)
    monkeypatch.setattr(ui, "render_look", slow)
    section.detail_check.click()
    _wait_until(started.is_set)
    section.set_target(photo, "B")
    release.set()
    _wait_until(lambda: section.raw is not None and section._job is None)
    assert not section.detail_check.isChecked() and not section._results
    section.set_target(photo, "")
    _wait_until(lambda: "细节增强" in window.preview_panel._preview_note)
    assert section.detail_check.isChecked() and section._selection() in section._results


def test_no_look_remains_selectable_without_sony_tables(tmp_path, monkeypatch):
    raw = tmp_path / "原片.ARW"
    raw.touch()
    def no_tables(*_args):
        raise ValueError("缺少机内外观表")
    monkeypatch.setattr(task, "_run", no_tables)
    info = task.read_choices(raw, "", tmp_path, lambda: False)
    section = ui.SonyLookSection(export_format=QComboBox())
    try:
        section.photo = raw
        section._load_choices(info)
        assert section._selection().look == ui.NO_LOOK and section.look.currentText() == ui.RAW_BASE_LABEL
        assert "缺少机内外观表" in section.status.text()
        section.brand.setCurrentIndex(section.brand.findData("fuji-astia-100f"))
        assert section._selection().brand_lut == "fuji-astia-100f" and section.use_development
        section.mode.setCurrentIndex(section.mode.findData("denoise"))
        assert section._selection().look == ui.NO_LOOK and section.look.count() == 1
        assert section.look.currentText() == "无机内外观"
        section.mode.setCurrentIndex(section.mode.findData("raw"))
        assert section._selection().look == ui.NO_LOOK and section.look.currentText() == ui.RAW_BASE_LABEL
    finally:
        section.shutdown()
        section.deleteLater()


def test_full_resolution_qimage_uses_exact_export_channels(tmp_path, monkeypatch):
    raw = tmp_path / "照片.ARW"
    a = np.zeros((11, 17, 3), dtype=np.uint16)
    a[:, :] = [0xa1b2, 0x34ff, 0x8510]
    np.save(tmp_path / "pixels.npy", a)
    (tmp_path / "result.json").write_text('{"width":17,"height":11,"detail":"ok"}')
    monkeypatch.setattr(task, "_run", lambda *args: None)
    frame, detail = task.render_look(raw, "FL", "raw", None, tmp_path, lambda: False)
    assert frame.size().width() == 17 and frame.size().height() == 11 and detail == "ok"
    assert frame.pixelColor(10, 6).getRgb() == (0xa1, 0x34, 0x85, 255)


def test_output_allocation_reserves_sidecar_and_sibling_case(tmp_path, monkeypatch):
    raw = tmp_path / "拍猫.arw"
    raw.touch()
    assert task._sibling(tmp_path / "拍猫.png", (".arw",)).samefile(raw)
    (tmp_path / "拍猫_FL_acr.xmp").touch()
    args = []
    monkeypatch.setattr(task, "_run", lambda action, folder, argv, cancelled: args.extend(argv))
    out = task.export_look(raw, "FL", "acr", "png", "", tmp_path, lambda: False)
    assert out == tmp_path / "拍猫_FL_acr_2.png" and Path(args[-1]) == out


def test_pasted_windows_quotes_and_local_urls(tmp_path):
    from PyQt6.QtCore import QUrl
    raw = tmp_path / "鸟 镜头.ARW"
    assert task.input_path(f'"{raw}"', raw) == raw
    assert task.input_path(QUrl.fromLocalFile(str(raw)).toString(QUrl.ComponentFormattingOption.FullyEncoded), raw) == raw
    assert task.input_path("导出样张", raw) == tmp_path / "导出样张"
