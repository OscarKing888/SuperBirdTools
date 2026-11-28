"""默认布局、选图模式与鼠标所在区域的实际窗口交互。"""
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QToolBar

from SuperViewer.superviewer import paths_settings
from SuperViewer.superviewer.ui_theme import build_palette
from SuperViewer.tests.test_directory_selection_responsiveness import _wait_until, window


@pytest.fixture
def photos(window, tmp_path, monkeypatch):
    directory = tmp_path / "照片目录"
    directory.mkdir()
    paths = []
    for n in range(30):
        path = directory / f"照片-{n:02d}.jpg"
        Image.new("RGB", (240, 160), (30, 40 + n * 4, 90)).save(path)
        paths.append(str(path))
    files = window._file_list
    monkeypatch.setattr(files, "_start_metadata_loader", lambda *_: None)
    monkeypatch.setattr(files, "_schedule_persistent_thumb_cache_build", lambda *_: None)
    window.resize(1800, 820)
    window.show()
    window._on_directory_selected(str(directory))
    _wait_until(lambda: files._thumb_row_count() == len(paths) and window.preview_panel.current_path() == paths[0])
    return paths


def _layout_button(window, label):
    toolbar = window.findChild(QToolBar, "viewLayoutToolBar")
    action = next(action for action in toolbar.actions() if action.text() == label)
    return toolbar.widgetForAction(action)


def _assert_viewing_layout(window):
    splitter = window._main_splitter
    assert splitter.sizes()[0] == 0
    assert splitter.sizes()[3] == window.media_info_stack.minimumWidth()
    assert window.media_info_stack.isVisible() and window.preview_panel.canvas.isVisible()
    _assert_three_columns(window)
    assert not window.ab_preview.enabled.isChecked()
    assert window.image_info_tabs.currentWidget() is window.image_info_panel


def _assert_three_columns(window):
    grid = window._file_list._list_widget
    assert window._file_list.preview_quick_size() == 128
    assert grid.isVisible()
    rects = [grid.visualRect(grid.model().index(i, 0)) for i in range(4)]
    assert rects[0].top() == rects[1].top() == rects[2].top() < rects[3].top()
    assert rects[2].right() < grid.viewport().width()
    assert rects[0].left() == rects[3].left()


def _assert_default_layout(window):
    splitter = window._main_splitter
    assert all(width > 0 for width in splitter.sizes())
    assert window._dir_browser.width() == splitter.sizes()[0] >= window._dir_browser.minimumWidth()
    assert window._dir_browser.isVisible() and window.preview_panel.canvas.isVisible()
    assert not window.ab_preview.enabled.isChecked()
    assert splitter.sizes()[3] == window.media_info_stack.minimumWidth()
    _assert_three_columns(window)


@pytest.mark.parametrize("width,theme,points", [(1280, "dark", 16), (2340, "light", 11)])
def test_button_restores_three_columns_and_minimum_details(window, photos, width, theme, points):
    window.setPalette(build_palette(theme))
    font = window.font()
    font.setPointSize(points)
    window.setFont(font)
    window.resize(width, 760)
    files = window._file_list
    files._btn_list.click()
    files._size_slider.setValue(2)
    files._filter_edit.setText("照片")
    files.set_pending_selection(photos[1:3], current_path=photos[2])
    window.image_info_tabs.setCurrentWidget(window.tags_info_panel)
    splitter = window._main_splitter
    splitter.setSizes([240, 0, 1000, 0])
    QApplication.processEvents()

    button = _layout_button(window, "选图模式")
    default_button = _layout_button(window, "默认布局")
    assert default_button.isVisible() and default_button.accessibleName() == "默认布局"
    assert button.isVisible() and button.accessibleName() == "选图模式"
    assert default_button.geometry().right() < button.geometry().left()
    assert 0 <= window.width() - button.mapTo(window, button.rect().topRight()).x() <= 16
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    QApplication.processEvents()
    _assert_viewing_layout(window)
    assert files._filter_edit.text() == "照片"
    assert set(files.selected_photo_paths()) == set(photos[1:3])
    assert window.preview_panel.current_path() == photos[2]
    original = splitter.sizes()
    window.resize(width + 150, 760)
    QApplication.processEvents()
    assert splitter.sizes() == [0, original[1], original[2] + 150, original[3]]

    splitter.setSizes([0, original[1] + 80, original[2], original[3] + 70])
    assert splitter.sizes()[3] > original[3]
    for _ in range(2):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        _assert_viewing_layout(window)
    _wait_until(lambda: (paths_settings.load_main_splitter_state_from_settings() or {}).get("sizes") == splitter.sizes())


def test_default_and_selection_share_sidebar_widths_and_give_remaining_space_to_preview(window, photos):
    files = window._file_list
    directory = files.get_current_dir()
    default = _layout_button(window, "默认布局")
    selection = _layout_button(window, "选图模式")
    splitter = window._main_splitter
    factory_sizes = splitter.sizes()
    files._filter_edit.setText("照片")
    files.set_pending_selection(photos[2:4], current_path=photos[3])
    selection.click()
    QApplication.processEvents()
    _assert_viewing_layout(window)
    selection_sizes = splitter.sizes()
    for _ in range(2):
        default.setFocus()
        QTest.keyClick(default, Qt.Key.Key_Space)
        QApplication.processEvents()
        _assert_default_layout(window)
        directory_width, thumbs, preview, details = splitter.sizes()
        assert selection_sizes == [0, thumbs, preview + directory_width, details]
        assert splitter.sizes() == factory_sizes
        assert files.get_current_dir() == directory and files._filter_edit.text() == "照片"
        assert set(files.selected_photo_paths()) == set(photos[2:4])
        assert window.preview_panel.current_path() == photos[3]
    # 收起文件栏时宽度应全部给预览，展开后回到原来的三列。
    splitter.toggle_panel_for_handle(splitter.handle(2))
    QApplication.processEvents()
    assert splitter.sizes() == [directory_width, 0, preview + thumbs, details]
    splitter.toggle_panel_for_handle(splitter.handle(2))
    QApplication.processEvents()
    assert splitter.sizes() == factory_sizes
    _assert_default_layout(window)
    files._btn_list.click()
    files._size_slider.setValue(1)
    window.image_info_tabs.setCurrentWidget(window.tags_info_panel)
    QTest.mouseClick(default, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    _assert_default_layout(window)
    assert window.image_info_tabs.currentWidget() is window.tags_info_panel
    selection.click()
    QApplication.processEvents()
    _assert_viewing_layout(window)


@pytest.mark.parametrize("label,assert_layout", [("默认布局", _assert_default_layout), ("选图模式", _assert_viewing_layout)])
def test_layout_after_ab_keeps_active_photo_and_wins_over_queued_restore(window, photos, label, assert_layout):
    ab = window.ab_preview
    ab.enabled.setChecked(True)
    ab.activate("a")
    window._file_list.set_pending_selection(photos[4:6], current_path=photos[4])
    assert ab.active_path() == photos[4] and window.preview_panel.current_path() == photos[0]
    _layout_button(window, label).click()
    QApplication.processEvents()
    assert_layout(window)
    assert window.preview_panel.current_path() == photos[4]
    assert window.image_info_panel.current_photo_path() == photos[4]
    assert set(window._file_list.selected_photo_paths()) == set(photos[4:6])
    splitter = window._main_splitter
    splitter.setSizes([170, 630, 600, 350])
    ab.enabled.setChecked(True)
    ab.enabled.setChecked(False)
    _layout_button(window, label).click()
    preset_sizes = splitter.sizes()
    QApplication.processEvents()
    assert_layout(window)
    assert splitter.sizes() == preset_sizes


def test_narrow_window_keeps_each_panes_mouse_area_and_three_compact_columns(window, photos):
    window.resize(900, 600)
    files = window._file_list
    splitter = window._main_splitter
    canvas = window.preview_panel.canvas
    for use_preset in (False, True):
        if use_preset:
            _layout_button(window, "选图模式").click()
        QApplication.processEvents()
        for i, width in enumerate(splitter.sizes()):
            if width:
                assert splitter.widget(i).width() == width
        for x in (2, canvas.width() // 2, canvas.width() - 3):
            point = canvas.mapTo(window, QPoint(x, canvas.height() // 2))
            assert window.childAt(point) is canvas
        files._list_widget.setFocus()
        before = window.preview_panel.current_display_scale_percent()
        _wheel_at(window, canvas, pixels=30)
        assert window.preview_panel.current_display_scale_percent() > before
    _assert_viewing_layout(window)
    selected_sizes = splitter.sizes()
    _layout_button(window, "默认布局").click()
    QApplication.processEvents()
    _assert_default_layout(window)
    directory, thumbnails, preview, details = splitter.sizes()
    assert selected_sizes == [0, thumbnails, directory + preview, details]
    _layout_button(window, "选图模式").click()
    QApplication.processEvents()
    splitter.toggle_panel_for_handle(splitter.handle(1))
    QApplication.processEvents()
    assert splitter.sizes()[0] > 0 and splitter.sizes()[3] > 0
    splitter.toggle_panel_for_handle(splitter.handle(1))
    QApplication.processEvents()
    _assert_viewing_layout(window)
    files._size_slider.setValue(1)
    assert files._list_widget.gridSize() == files.thumbnail_delegate_class.grid_size(256)


@pytest.mark.parametrize("label", ["默认布局", "选图模式"])
def test_saved_layout_reopens_in_a_narrow_window(window, photos, label):
    from SuperViewer.main import MainWindow

    _layout_button(window, "选图模式").click()
    if label == "默认布局":
        _layout_button(window, label).click()
    window._save_main_splitter_state()
    state = paths_settings.load_main_splitter_state_from_settings()
    assert state["compact_thumbnail_grid"] is True
    reopened = MainWindow(initial_received_files=["skip-restore"])
    try:
        reopened.resize(window.size())
        reopened.show()
        QApplication.processEvents()
        assert reopened._main_splitter.sizes() == state["sizes"]
        reopened.resize(900, 600)
        QApplication.processEvents()
        grid = reopened._file_list._list_widget
        assert (reopened._main_splitter.sizes()[0] > 0) == (label == "默认布局")
        assert reopened._main_splitter.sizes()[3] == reopened.media_info_stack.minimumWidth()
        assert grid.viewport().width() // grid.gridSize().width() == 3
    finally:
        reopened.close()
        _wait_until(lambda: reopened._shutdown_finalized)
        reopened.deleteLater()


def _wheel_at(window, widget, *, pixels=0, angle=0):
    # 把事件发给顶层窗口，让 Qt 按指针位置命中控件，覆盖列表仍持有焦点的情形。
    pos = widget.mapTo(window, widget.rect().center())
    event = QWheelEvent(QPointF(pos), QPointF(window.mapToGlobal(pos)), QPoint(0, pixels), QPoint(0, angle),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(window.windowHandle(), event)


@pytest.mark.parametrize("pixels,angle", [(0, 120), (36, 0), (36, 120)])
def test_wheel_follows_pointer_with_thumbnail_focus(window, photos, pixels, angle):
    grid = window._file_list._list_widget
    canvas = window.preview_panel.canvas
    first = grid.visualRect(grid.model().index(0, 0)).center()
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=first)
    assert grid.hasFocus()
    before = window.preview_panel.current_display_scale_percent()
    bar = grid.verticalScrollBar()
    _wheel_at(window, grid.viewport(), pixels=-pixels, angle=-angle)
    scrolled = bar.value()
    assert scrolled > 0
    assert window.preview_panel.current_display_scale_percent() == before
    _wheel_at(window, canvas, pixels=pixels, angle=angle)
    assert window.preview_panel.current_display_scale_percent() > before
    assert bar.value() == scrolled
    _wheel_at(window, canvas, pixels=-pixels, angle=-angle)
    assert window.preview_panel.current_display_scale_percent() == pytest.approx(before)
    assert bar.value() == scrolled
