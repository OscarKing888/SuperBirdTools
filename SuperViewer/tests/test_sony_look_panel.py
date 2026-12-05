"""真实 Camera RAW 页、活动视口和页内导出的联动回归。"""
import threading
from pathlib import Path

import numpy as np
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog

from SuperViewer.superviewer import sony_look_section as ui, sony_look_task as task
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until


def _open(window, tmp_path, monkeypatch):
    photo = tmp_path / "机内外观.png"
    Image.new("RGB", (64, 48), (32, 60, 12)).save(photo)
    raw = photo.with_suffix(".ARW")
    raw.write_bytes(b"raw")
    calls = []

    def choices(photo, hint, folder, cancelled):
        calls.append("catalogue")
        return dict(raw=raw, external=photo, shot="Standard", looks={"Standard": "ST", "FL": "FL"},
                    adobe="Adobe AI 降噪缓存")

    def render(raw, look, mode, external, folder, cancelled):
        calls.append(("render", raw, look, mode, external))
        frame = QImage(64, 48, QImage.Format.Format_RGB32)
        frame.fill(QColor(148, 72, 52))
        return frame, ""

    def export(raw, label, mode, fmt, directory, folder, cancelled):
        assert folder.is_dir()
        calls.append(("export", label, mode, fmt, directory))
        return raw.with_name(raw.stem + "_FL.png")

    monkeypatch.setattr(ui, "read_choices", choices)
    monkeypatch.setattr(ui, "render_look", render)
    monkeypatch.setattr(ui, "export_look", export)
    for method in ("getSaveFileName", "getOpenFileName", "getExistingDirectory"):
        monkeypatch.setattr(QFileDialog, method, lambda *args: (_ for _ in ()).throw(AssertionError("unexpected picker")))
    window.show()
    window._on_file_selected_from_list(str(photo))
    window.image_info_tabs.setCurrentWidget(window.camera_raw_panel)
    section = window.camera_raw_panel.sony_looks
    _wait_until(lambda: section.look.count() == 2 and section._job is None)
    section.look.setCurrentIndex(section.look.findData("FL"))
    return section, photo, calls


def test_inline_apply_before_export_and_change_of_mode(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    preview = window.preview_panel
    assert section.isVisible() and section.is_expanded() and section.window() is window
    assert section.raw_field.text() == str(photo.with_suffix(".ARW"))
    assert section.mode.currentData() == "external"
    section.header_button.setFocus()
    for _ in range(2):
        QTest.keyClick(section.header_button, Qt.Key.Key_Space)
        assert not section.is_expanded()
        QTest.keyClick(section.header_button, Qt.Key.Key_Space)
    assert section.look.currentData() == "FL" and calls == ["catalogue"]
    section.apply_button.click()
    _wait_until(lambda: preview.preview_source_mode() == "edited" and preview._full_preview_loaded)
    assert "索尼外观 FL" in preview._preview_note
    def red():
        return preview.canvas._source_pixmap.toImage().pixelColor(5, 5).red()
    assert red() == 148 and preview.get_preview_image_size() == (64, 48)
    preview.set_edit_before(True)
    _wait_until(lambda: preview._full_preview_loaded and red() == 32)
    preview.set_edit_before(False)
    _wait_until(lambda: preview._full_preview_loaded and red() == 148)
    section.export_button.click()
    _wait_until(lambda: section._job is None)
    assert [c[0] for c in calls[1:]] == ["render", "export"]
    section.mode.setCurrentIndex(section.mode.findData("acr"))
    assert section._result_dir is None and section.export_button.isEnabled()
    section.format.setCurrentIndex(section.format.findData("jpeg"))
    section.directory.setText(str(tmp_path))
    section.export_button.click()
    _wait_until(lambda: section.status.text().startswith("已导出"))
    assert calls[-2][2:4] == ("FL", "acr")
    assert calls[-1] == ("export", "FL", "acr", "jpeg", str(tmp_path))
    assert QApplication.activeModalWidget() is None
    # 常规编辑接管同一视口后，不应再显示上一次 Sony 成片。
    window.camera_raw_panel.editing_started.emit(str(photo))
    _wait_until(lambda: preview not in window._photo_edit_preview._sony_looks)


def test_late_apply_cannot_land_on_another_photo_or_side(window, tmp_path, monkeypatch):
    section, photo, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    def slow(*args):
        started.set()
        assert release.wait(3)
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(QColor("red"))
        return image, ""
    monkeypatch.setattr(ui, "render_look", slow)
    window.ab_preview.enabled.setChecked(True)
    _wait_until(lambda: section._job is None and section.look.count() == 2)
    section.apply_button.click()
    _wait_until(started.is_set)
    window.ab_preview.activate("a")
    release.set()
    _wait_until(lambda: section._job is None and section.look.count() == 2)
    assert not window._photo_edit_preview._sony_looks
    other = tmp_path / "另一张.jpg"
    Image.new("RGB", (40, 30)).save(other)
    window._on_file_selected_from_list(str(other))
    assert not section.isVisible() and section._result_dir is None


def test_cancelled_direct_export_does_not_publish(window, tmp_path, monkeypatch):
    section, _, calls = _open(window, tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    def slow(*args):
        started.set()
        assert release.wait(3)
        return QImage(4, 3, QImage.Format.Format_RGB32), ""
    monkeypatch.setattr(ui, "render_look", slow)
    section.export_button.click()
    _wait_until(started.is_set)
    assert section.apply_button.text() == "取消"
    section.apply_button.click()
    release.set()
    _wait_until(lambda: section._job is None)
    assert calls == ["catalogue"] and section._result_dir is None
    assert section.status.text() == "已取消"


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
