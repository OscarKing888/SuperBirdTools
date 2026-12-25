"""显影预览立即切换来源，等待期间不调用普通调色渲染，也不会覆盖手动选择。"""
import threading

from PyQt6.QtWidgets import QApplication

from SuperViewer.superviewer import sony_look_section as ui
from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from SuperViewer.tests.test_sony_look_panel import _open


def _delay_development(monkeypatch):
    started, release = threading.Event(), threading.Event()
    render = ui.render_look

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(8)
        return render(*args, **kwargs)

    monkeypatch.setattr(ui, "render_look", slow)
    return started, release


def test_denoise_and_lut_route_to_current_edit_without_flashing_original(window, tmp_path, monkeypatch):
    s, _, calls = _open(window, tmp_path, monkeypatch, choose=None)
    preview = window.preview_panel
    toolbar = window.ab_preview.b_panel
    menu = toolbar.source_menu
    started, release = _delay_development(monkeypatch)
    source = preview.canvas._source_pixmap.cacheKey()
    requests = []
    renderer = window._photo_edit.request_render

    def track(path, consumer, **kwargs):
        if consumer is preview:
            requests.append(path)
        return renderer(path, consumer, **kwargs)

    monkeypatch.setattr(window._photo_edit, "request_render", track)
    try:
        s.mode.setCurrentIndex(s.mode.findData("denoise"))
        s.brand.setCurrentIndex(s.brand.findData("bird_n"))
        assert preview.preview_source_mode() == "edited" and not preview.edit_before()
        assert menu.group.checkedAction().data() == "edited"
        assert "内置降噪" in menu.group.checkedAction().text() and "磁盘成片" in menu.mode_actions["denoised"].text()
        assert window.preview_a.preview_source_mode() != "edited"
        _wait_until(started.is_set)
        QApplication.processEvents()
        assert not requests and not preview._full_preview_loaded
        assert preview.canvas._source_pixmap.cacheKey() == source
    finally:
        release.set()
    _wait_until(lambda: preview._full_preview_loaded and "尼康 Standard" in preview._preview_note)
    assert "内置降噪" in preview._preview_note
    assert not requests and menu.group.checkedAction().text() == "编辑效果 · 内置降噪"
    assert s.live_lut_allowed((64, 48)) and not s.live_lut_allowed((70, 48))
    s.mode.setCurrentIndex(s.mode.findData("raw"))
    assert "RAW 显影" in menu.group.checkedAction().text()
    _wait_until(lambda: preview._full_preview_loaded and "RAW 显影" in preview._preview_note)
    assert "内置降噪" not in preview._preview_note and "RAW 显影" in toolbar.raw_toggle.accessibleName()
    assert "尼康 Standard" in preview._preview_note and calls[-1][3] == "raw"
    assert not requests


def test_manual_preview_choice_while_denoising_wins_until_next_edit(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    preview = window.preview_panel
    menu = window.ab_preview.b_panel.source_menu
    started, release = _delay_development(monkeypatch)
    try:
        s.mode.setCurrentIndex(s.mode.findData("denoise"))
        _wait_until(started.is_set)
        menu.mode_actions["default"].trigger()
        assert not s.preview_pending()
        assert not s.live_lut_allowed()
    finally:
        release.set()
    _wait_until(lambda: not s._job and preview._full_preview_loaded)
    assert preview.preview_source_mode() == "default"
    s.brand.setCurrentIndex(s.brand.findData("bird_n"))
    assert preview.preview_source_mode() == "edited" and not preview.edit_before()
    _wait_until(lambda: preview._full_preview_loaded and "尼康 Standard" in preview._preview_note)
    assert "内置降噪" in preview._preview_note
    # 再次选择当前已有缓存的风格，也应直接从其它来源返回编辑效果。
    menu.mode_actions["default"].trigger()
    s.brand.activated.emit(s.brand.currentIndex())
    assert preview.preview_source_mode() == "edited" and preview._full_preview_loaded
    assert "尼康 Standard" in preview._preview_note


def test_cancel_while_updating_preview_restores_previous_frame_and_label(window, tmp_path, monkeypatch):
    s, _, _ = _open(window, tmp_path, monkeypatch)
    preview = window.preview_panel
    menu = window.ab_preview.b_panel.source_menu
    _wait_until(lambda: "索尼外观 FL" in preview._preview_note)
    before = preview.canvas._source_pixmap.toImage()
    caption = menu.group.checkedAction().text()
    started, release = _delay_development(monkeypatch)
    try:
        s.mode.setCurrentIndex(s.mode.findData("denoise"))
        _wait_until(started.is_set)
        s._cancel()
    finally:
        release.set()
    _wait_until(lambda: not s._job and preview._full_preview_loaded)
    assert preview.canvas._source_pixmap.toImage() == before
    assert menu.group.checkedAction().text() == caption and "索尼外观 FL" in preview._preview_note


def test_editing_disk_denoised_file_has_separate_caption(window, tmp_path, monkeypatch):
    from PIL import Image
    from image_denoise.export import _prepare_sidecar

    _, photo, _ = _open(window, tmp_path, monkeypatch, choose=None)
    clean = tmp_path / "降噪.png"
    Image.new("RGB", (64, 48), (32, 32, 32)).save(clean)
    _prepare_sidecar(photo, clean.with_suffix(".xmp"), 64, 48)
    session = window._photo_edit.session()
    session.add_denoised(clean)
    key = session.state.active
    window._photo_edit.select_input("original")
    window._photo_edit.select_input(key)
    menu = window.ab_preview.b_panel.source_menu
    assert menu.mode_actions["edited"].text() == "编辑效果 · 降噪成片"
    window._photo_edit.select_input("original")
    assert menu.mode_actions["edited"].text() == "编辑效果"
