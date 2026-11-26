"""原生 Tab、序列播放和快/清晰两阶段的真实 Qt 事件回归。"""
import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QKeyEvent, QImage, QPalette
from PyQt6.QtWidgets import QLabel

from test_editor_dejitter import window, _APP
from test_dejitter_tab import setup_tab, analyze, sequence
from test_reference_tracking import wait_until
from PIL import Image

from birdstamp.gui.editor_photo_list import (
    PhotoListItem, PHOTO_COL_ROW, PHOTO_LIST_PATH_ROLE, PHOTO_LIST_PHOTO_INFO_ROLE,
)
from birdstamp.gui.editor_utils import path_key
from birdstamp.gui.editor_sequence_preview_worker import EditorSequencePreviewWorker
from birdstamp.gui import editor_options, editor_renderer


def populate(window, paths):
    window.photo_list.blockSignals(True)
    for path in paths:
        item = PhotoListItem([''] * 10)
        item.setData(PHOTO_COL_ROW, PHOTO_LIST_PATH_ROLE, str(path))
        window.photo_list.addTopLevelItem(item)
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(paths[0]))
    window.photo_list.blockSignals(False)
    window.current_path = paths[0]


def key(window, kind, code, repeat=False):
    event = QKeyEvent(kind, code, Qt.KeyboardModifier.NoModifier, '', repeat)
    _APP.sendEvent(window.photo_list._tree_widget, event)


def test_media_controls_follow_dark_and_light_palette(window):
    transport = window.sequence_transport
    buttons = (transport.play, transport.first, transport.previous, transport.next, transport.last,
               window.ab_preview.a_panel.play, window.ab_preview.b_panel.play,
               window.ab_preview.a_panel.first, window.ab_preview.a_panel.last,
               window.ab_preview.b_panel.first, window.ab_preview.b_panel.last)
    original = QPalette(window.palette())
    try:
        for background, foreground in (('#202020', '#eeeeee'), ('#f0f0f0', '#202020')):
            palette = QPalette(original)
            palette.setColor(QPalette.ColorRole.Window, QColor(background))
            palette.setColor(QPalette.ColorRole.ButtonText, QColor(foreground))
            window.setStyleSheet('')
            window.setPalette(palette)
            window._apply_system_adaptive_style()
            for button in buttons:
                image = button.icon().pixmap(button.iconSize()).toImage()
                pixels = (image.pixelColor(x, y) for y in range(image.height())
                          for x in range(image.width()))
                color = max(pixels, key=lambda pixel: pixel.alpha())
                assert color.name() == foreground
            transport.mode = 'play'
            transport._update_play_button()
            image = transport.play.icon().pixmap(transport.play.iconSize()).toImage()
            color = max((image.pixelColor(x, y) for y in range(image.height())
                         for x in range(image.width())), key=lambda pixel: pixel.alpha())
            assert color.name() == foreground
            transport.stop(commit=False)
    finally:
        window.setStyleSheet('')
        window.setPalette(original)
        window._apply_system_adaptive_style()


def test_native_tabs_and_filmstrip_real_selection(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    transport = window.sequence_transport
    assert window.dejitter_view_tabs.currentIndex() == 1
    assert not window.dejitter_view_bar.findChildren(QLabel)
    assert not transport.panel.isHidden()
    assert transport.strip.count() == 2
    assert '参考' in transport.strip.item(0).text()
    assert not transport.strip.item(1).icon().isNull()
    transport.strip.setCurrentRow(1)
    assert window.current_path == paths[1]
    assert window.photo_list.currentItem() is window._find_photo_item_by_path(paths[1])
    assert transport.position.text() == '照片 2 / 2'
    assert window.preview_label.canvas._source_pixmap is not None
    assert path_key(paths[1]) not in window._sequence_frames  # 首帧立即来自小预览。
    wait_until(lambda: path_key(paths[1]) in window._sequence_frames and window._sequence_worker is None)
    transport.previous.click()
    assert window.current_path == paths[0]
    assert not transport.first.isEnabled() and transport.last.isEnabled()
    transport.last.click()
    assert window.current_path == paths[-1]
    assert transport.first.isEnabled() and not transport.last.isEnabled()
    transport.first.click()
    assert window.current_path == paths[0]
    window.dejitter_view_tabs.setCurrentIndex(0)
    assert not transport.panel.isHidden()
    assert transport.strip.count() == len(paths)
    assert transport.strip.item(0).text() == '1'
    wait_until(lambda: window._preview_decode_worker is None)


def test_original_playback_controls_work_on_both_ab_sides_without_analysis(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    window.export_tabs.setCurrentIndex(0)
    assert window._sequence_preview is None
    transport = window.sequence_transport
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(paths[1]))
    assert not transport.panel.isHidden()
    assert transport.strip.count() == len(paths)
    assert transport.play.isEnabled() and window.ab_preview.b_panel.play.isEnabled()
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(paths[0]))

    ab = window.ab_preview
    ab.enabled.setChecked(True)
    wait_until(lambda: ab.worker is None and not ab.pending)
    ab.a_panel.play.click()
    assert ab.active_side == 'a' and transport.mode == 'source_play'
    transport.timer.stop()
    transport._tick()
    assert ab.path == paths[1] and window.current_path == paths[0]
    wait_until(lambda: ab.image is not None and ab.path == paths[1])
    assert ab.preview.canvas._source_pixmap is not None
    source_entry = transport.source_preview(paths[1])
    assert source_entry is not None and max(source_entry[0].size) <= 512
    source_entry[0].close()
    transport.stop()
    wait_until(lambda: ab.worker is None and not ab.pending)
    assert ab.image is not None and ab.path == paths[1]

    ab.select_a(paths[0])
    ab.b_panel.play.click()
    assert ab.active_side == 'b' and transport.mode == 'source_play'
    transport.timer.stop()
    transport._tick()
    assert window.current_path == paths[1] and ab.path == paths[0]
    wait_until(lambda: window.current_source_image is not None and window._preview_is_quick)
    assert window.preview_label.canvas._source_pixmap is not None
    transport.stop()
    wait_until(lambda: window._preview_decode_worker is None)


def test_ab_side_first_last_buttons_jump_only_their_side(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    window.export_tabs.setCurrentIndex(0)
    transport = window.sequence_transport
    ab = window.ab_preview
    transport.sync()
    assert not ab.b_panel.first.isEnabled() and ab.b_panel.last.isEnabled()
    assert not ab.a_panel.first.isEnabled() and not ab.a_panel.last.isEnabled()
    ab.b_panel.last.click()
    assert window.current_path == paths[-1]
    assert ab.b_panel.first.isEnabled() and not ab.b_panel.last.isEnabled()

    ab.enabled.setChecked(True)
    wait_until(lambda: ab.worker is None and not ab.pending)
    ab.select_a(paths[0])
    ab.a_panel.last.click()
    assert ab.active_side == 'a' and transport.mode is None
    assert ab.path == paths[-1] and window.current_path == paths[-1]
    ab.select_a(paths[-1])
    ab.b_panel.first.click()
    assert ab.active_side == 'b'
    assert window.current_path == paths[0] and ab.path == paths[-1]
    assert not ab.b_panel.first.isEnabled() and not ab.a_panel.last.isEnabled()
    ab.a_panel.first.click()
    assert ab.active_side == 'a' and ab.path == paths[0] and window.current_path == paths[0]
    wait_until(lambda: ab.worker is None and not ab.pending and window._preview_decode_worker is None)


def test_single_original_view_playback_stays_quick_until_pause(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    window.export_tabs.setCurrentIndex(0)
    transport = window.sequence_transport
    transport.sync()
    window.ab_preview.b_panel.play.click()
    wait_until(lambda: transport.mode == 'source_play')
    transport.timer.stop()
    wait_until(lambda: window._source_signature(paths[1]) in transport._source_cache)
    transport._tick()
    assert window.current_path == paths[1]
    wait_until(lambda: window.current_source_image is not None and window._preview_is_quick)
    transport.stop()
    wait_until(lambda: window.current_source_image is not None and not window._preview_is_quick
               and window._preview_decode_worker is None)


def test_source_playback_tick_cost_does_not_scale_with_photo_list(window, monkeypatch, tmp_path):
    paths = []
    for index in range(120):
        path = tmp_path / f'连拍_{index:03d}.jpg'
        Image.new('RGB', (64, 48), (index, 80, 40)).save(path)
        paths.append(path)
    populate(window, paths)
    window.export_tabs.setCurrentIndex(0)
    transport = window.sequence_transport
    transport.sync()
    window.ab_preview.b_panel.play.click()
    wait_until(lambda: transport.mode == 'source_play')
    transport.timer.stop()
    wait_until(lambda: window._source_signature(paths[1]) in transport._source_cache)

    # 选图会回写照片信息角色；它不改变序列，不能触发整表重扫。
    item = window._find_photo_item_by_path(paths[5])
    transport._source_scan_timer.stop()
    item.setData(PHOTO_COL_ROW, PHOTO_LIST_PHOTO_INFO_ROLE, {'title': '白鹭'})
    assert not transport._source_scan_timer.isActive()

    calls = {'signature': 0, 'list': 0}
    signature, list_paths = window._source_signature, window._list_photo_paths
    def counted_signature(path):
        calls['signature'] += 1
        return signature(path)
    def counted_list():
        calls['list'] += 1
        return list_paths()
    monkeypatch.setattr(window, '_source_signature', counted_signature)
    monkeypatch.setattr(window, '_list_photo_paths', counted_list)
    transport._tick()
    assert window.current_path == paths[1]
    assert calls['list'] == 0
    assert calls['signature'] < 30, calls  # 只看目标帧及附近预取，不随列表长度增长。

    # 路径角色变化才使序列失效并重扫。
    renamed = tmp_path / '改名.jpg'
    item.setData(PHOTO_COL_ROW, PHOTO_LIST_PATH_ROLE, str(renamed))
    assert transport._source_scan_timer.isActive()
    assert transport._active_paths() == (*paths[:5], renamed, *paths[6:])
    assert calls['list'] == 1
    transport.stop(commit=False)
    wait_until(lambda: window._preview_decode_worker is None)


@pytest.mark.parametrize('commit', [False, True])
def test_source_playback_defers_template_overlay_until_stop(window, monkeypatch, tmp_path, commit):
    paths = []
    for index in range(3):
        path = tmp_path / f'模板_{index}.jpg'
        Image.new('RGB', (64, 48), (index * 60, 90, 40)).save(path)
        paths.append(path)
    populate(window, paths)
    window.export_tabs.setCurrentIndex(0)
    window.draw_text_check.setChecked(True)
    transport = window.sequence_transport
    transport.sync()
    assert window._should_draw_template_overlay(
        window._render_settings_for_path(paths[0], prefer_current_ui=True))
    calls = []
    original = editor_renderer._render_template_overlay_in_crop_region
    def counted(image, **kwargs):
        calls.append(kwargs.get('metadata_context'))
        return original(image, **kwargs)
    monkeypatch.setattr(editor_renderer, '_render_template_overlay_in_crop_region', counted)

    window.ab_preview.b_panel.play.click()
    wait_until(lambda: transport.mode == 'source_play')
    assert transport.fast_playback
    wait_until(lambda: window._source_signature(paths[1]) in transport._source_cache)
    calls.clear()
    transport._tick()
    wait_until(lambda: window.current_path == paths[1] and window.current_source_image is not None)
    assert not calls  # 播放帧只显示原图快速帧，不排版模板。
    assert window._template_overlay_deferred

    transport.stop(commit=commit)
    assert not transport.fast_playback
    wait_until(lambda: window._preview_decode_worker is None and window.current_source_image is not None
               and not window._template_overlay_deferred)
    assert calls  # 停播后当前画面补画模板叠加。
    assert window.current_path == paths[1]


def test_ab_play_buttons_follow_each_sides_original_or_result_mode(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    window._set_dejitter_view('edit')
    ab = window.ab_preview
    ab.enabled.setChecked(True)
    wait_until(lambda: ab.worker is None and not ab.pending)
    ab.mode.setCurrentIndex(1)
    wait_until(lambda: ab.worker is None and not ab.pending)
    assert ab.a_panel.play.isEnabled() and ab.b_panel.play.isEnabled()

    ab.a_panel.play.click()
    transport = window.sequence_transport
    assert transport.mode == 'play' and ab.active_side == 'a'
    transport.timer.stop()
    transport._tick()
    assert ab.path == paths[1] and window.current_path == paths[0]
    transport.stop()

    ab.select_a(paths[0])
    ab.b_panel.play.click()
    assert transport.mode == 'source_play' and ab.active_side == 'b'
    transport.timer.stop()
    transport._tick()
    assert window.current_path == paths[1] and ab.path == paths[0]
    transport.stop()
    wait_until(lambda: window._preview_decode_worker is None and ab.worker is None)


def test_unanalysed_dejitter_original_held_key_uses_source_frames(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    assert window._sequence_preview is None
    key(window, QEvent.Type.KeyPress, Qt.Key.Key_Down, True)
    transport = window.sequence_transport
    assert transport.mode == 'source_keys' and window.current_path == paths[1]
    def quick_ready():
        entry = transport.source_preview(paths[1])
        if entry is None:
            return False
        entry[0].close()
        return window.preview_label.canvas._source_pixmap is not None
    wait_until(quick_ready)
    key(window, QEvent.Type.KeyRelease, Qt.Key.Key_Down)
    assert not transport.active
    wait_until(lambda: window.current_source_image is not None and window._preview_decode_worker is None)


def test_held_keys_use_quick_frames_until_physical_release(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    transport = window.sequence_transport
    commits = []
    original = window._on_photo_selected
    monkeypatch.setattr(window, '_on_photo_selected', lambda *args: (commits.append(window.current_path), original(*args))[-1])
    monkeypatch.setattr(window, '_start_preview_decode_worker', lambda *args: pytest.fail('播放不应解码编辑原图'))
    monkeypatch.setattr(window, '_schedule_async_bird_detect', lambda *args: pytest.fail('播放不应启动识别'))
    # 初次物理键正常选择；第一次重复开启精确定时器；后续重复不驱动画面。
    key(window, QEvent.Type.KeyPress, Qt.Key.Key_Down)
    assert window.current_path == paths[1]
    key(window, QEvent.Type.KeyPress, Qt.Key.Key_Up, True)
    assert transport.active
    assert window.current_path == paths[0]
    before = len(commits)
    key(window, QEvent.Type.KeyRelease, Qt.Key.Key_Up, True)
    key(window, QEvent.Type.KeyPress, Qt.Key.Key_Up, True)
    assert transport.active and len(commits) == before
    assert not window._sequence_upgrade_timer.isActive()
    assert window._sequence_worker is None
    assert window.preview_label.canvas._source_pixmap.toImage().convertToFormat(QImage.Format.Format_RGB888) == window._sequence_quick_frames[path_key(paths[0])].image
    key(window, QEvent.Type.KeyRelease, Qt.Key.Key_Up)
    assert not transport.active
    assert len(commits) == before + 1
    key(window, QEvent.Type.KeyRelease, Qt.Key.Key_Up)
    assert len(commits) == before + 1


def test_play_timer_loop_pause_and_tab_change(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    transport = window.sequence_transport
    transport.fps.setValue(20)
    assert transport.timer.interval() == 50
    monkeypatch.setattr(window, '_launch_sequence_worker', lambda **kw: pytest.fail('播放中不可请求清晰帧'))
    transport.play.click()
    assert transport.mode == 'play'
    wait_until(lambda: window.current_path == paths[1])
    wait_until(lambda: window.current_path == paths[0])
    assert transport.strip.currentRow() == 0
    transport.play.click()
    assert not transport.active
    assert not transport.timer.isActive()
    transport.play.click()
    window.dejitter_view_tabs.setCurrentIndex(0)
    assert not transport.active and not transport.panel.isHidden()
    wait_until(lambda: window._preview_decode_worker is None)


def test_auto_fps_uses_capture_time_result_with_playback_limit(window, monkeypatch, tmp_path):
    transport = window.sequence_transport
    populate(window, [tmp_path / '第一张.jpg', tmp_path / '第二张.jpg'])
    transport.sync()
    assert transport.auto_fps_button.text() == '自动'
    assert window.gif_export_panel.auto_fps_button.text() == '自动'
    assert window.video_export_panel.auto_fps_button.text() == '自动'
    assert transport.auto_fps_button.isEnabled()

    monkeypatch.setattr(window, '_calculate_auto_fps_from_photo_capture_times',
                        lambda: (120, 120.2, 2))
    transport.auto_fps_button.click()
    assert transport.fps.value() == 30
    assert transport.timer.interval() == round(1000 / 30)

    monkeypatch.setattr(window, '_calculate_auto_fps_from_photo_capture_times',
                        lambda: (12, 12.2, 2))
    transport.auto_fps_button.click()
    assert transport.fps.value() == 12
    assert transport.timer.interval() == round(1000 / 12)


def test_focus_loss_and_invalidation_stop_playback(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    transport = window.sequence_transport
    transport.play.click()
    _APP.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
    assert not transport.active
    transport.play.click()
    window._invalidate_sequence_preview()
    assert not transport.active
    assert not transport.paths and not window._sequence_quick_frames
    assert not transport.play.isEnabled()
    assert not window._sequence_upgrade_timer.isActive()


def test_worker_quick_frames_share_export_geometry_and_budget(sequence, monkeypatch):
    seeds, prepared = sequence
    monkeypatch.setattr(editor_options, 'DEJITTER_QUICK_MAX_EDGE', 128)
    worker = EditorSequencePreviewWorker(token=1, path=seeds[0].path, seeds=seeds)
    events, frames = [], {}
    worker.quick_ready.connect(lambda token, result, values: (events.append('quick'), frames.update(values)))
    worker.ready.connect(lambda *args: events.append('full'))
    worker.failed.connect(lambda *args: pytest.fail(str(args)))
    worker.run()
    assert events == ['quick', 'full']
    assert set(frames) == set(prepared.jobs)
    used = 0
    for key, frame in frames.items():
        width, height = prepared.source_sizes[key]
        assert frame.crop_plan[0] == tuple(value / (width if i % 2 == 0 else height)
                                          for i, value in enumerate(prepared.pixel_boxes[key]))
        assert frame.output_size == prepared.output_size
        assert max(frame.source_image.width(), frame.source_image.height()) <= 128
        used += frame.image.sizeInBytes() + frame.source_image.sizeInBytes()
    assert used <= editor_options.DEJITTER_QUICK_CACHE_BYTES


def test_quick_cache_budget_scales_with_sequence_size(sequence, monkeypatch):
    seeds, _ = sequence
    monkeypatch.setattr(editor_options, 'DEJITTER_QUICK_CACHE_BYTES', 8192)
    worker = EditorSequencePreviewWorker(token=1, path=seeds[0].path, seeds=seeds)
    sizes = []
    worker.quick_ready.connect(lambda token, result, frames: sizes.append(sum(
        frame.image.sizeInBytes() + frame.source_image.sizeInBytes() for frame in frames.values())))
    worker.run()
    assert sizes and sizes[0] <= 8192


def test_edit_hold_shows_source_tracking_then_commits_source_decode(window, monkeypatch):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    window.dejitter_view_tabs.setCurrentIndex(0)
    wait_until(lambda: window._preview_decode_worker is None)
    key(window, QEvent.Type.KeyPress, Qt.Key.Key_Down, True)
    transport = window.sequence_transport
    assert transport.active and window.current_path == paths[1]
    frame = window._sequence_quick_frames[path_key(paths[1])]
    assert window.preview_label.canvas._source_pixmap.toImage().convertToFormat(QImage.Format.Format_RGB888) == frame.source_image
    assert len(window.preview_label.canvas.reference_regions()) == 2
    key(window, QEvent.Type.KeyRelease, Qt.Key.Key_Down)
    wait_until(lambda: window.current_source_image is not None and window._preview_decode_worker is None)
    assert not transport.active
    assert window.current_photo_info.path == paths[1]


def test_reference_change_during_playback_preserves_per_photo_template_settings(window, monkeypatch):
    from copy import deepcopy
    from birdstamp.gui.editor import BirdStampEditorWindow
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    window.photo_render_overrides[path_key(paths[1])] = {'ratio': 1, 'crop_box': (.2, .2, .8, .8)}
    before = deepcopy(window.photo_render_overrides)
    window.sequence_transport.start('play', 1)
    window.sequence_transport._tick()
    assert window.current_path == paths[1]
    window.dejitter_reference_strength_slider.setValue(50)
    BirdStampEditorWindow._on_output_settings_changed(window)
    assert window.photo_render_overrides == before
    assert window.preview_label.canvas._source_pixmap is None
    window._preview_debounce_timer.stop()


def test_quick_to_full_upgrade_keeps_view_scale_and_position(window, monkeypatch):
    monkeypatch.setattr(editor_options, 'DEJITTER_QUICK_MAX_EDGE', 128)
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    canvas = window.preview_label.canvas
    canvas._zoom = 2.0
    before = canvas._display_rect()
    window.sequence_transport.next.click()
    quick = canvas._display_rect()
    assert quick.width() == pytest.approx(before.width(), rel=.01)
    assert quick.height() == pytest.approx(before.height(), rel=.01)
    wait_until(lambda: path_key(paths[1]) in window._sequence_frames and window._sequence_worker is None)
    full = canvas._display_rect()
    assert full.width() == pytest.approx(before.width(), rel=.01)
    assert full.height() == pytest.approx(before.height(), rel=.01)
    assert full.center().x() == pytest.approx(before.center().x(), abs=1)
    assert full.center().y() == pytest.approx(before.center().y(), abs=1)


@pytest.mark.parametrize('side', ['a', 'b'])
@pytest.mark.parametrize('mode', ['keys', 'play', 'source_keys', 'source_play'])
def test_focus_is_painted_on_quick_source_and_result_frames(window, monkeypatch, side, mode):
    paths, _, _ = setup_tab(window, monkeypatch)
    populate(window, paths)
    analyze(window)
    ab = window.ab_preview
    ab.enabled.setChecked(True)
    wait_until(lambda: ab.worker is None and not ab.pending)
    if side == 'a':
        ab.mode.setCurrentIndex(0 if mode.startswith('source') else 1)
        wait_until(lambda: ab.worker is None and not ab.pending)
    else:
        window._set_dejitter_view('edit' if mode.startswith('source') else 'result')
    ab.activate(side)
    (ab.a_panel if side == 'a' else ab.b_panel).overlays.focus.setChecked(True)
    ab.a_panel.center.setChecked(False)
    ab.b_panel.center.setChecked(False)
    transport = window.sequence_transport
    transport.start(mode, 1)
    transport.timer.stop()  # 手动推进一个节拍，让检查不受机器速度影响。
    transport._tick()
    canvas = ab.preview.canvas if side == 'a' else window.preview_label.canvas
    assert canvas._focus_box is not None
    with_focus = canvas.render_source_pixmap_with_overlays().toImage()
    (ab.a_panel if side == 'a' else ab.b_panel).overlays.focus.setChecked(False)
    without_focus = canvas.render_source_pixmap_with_overlays().toImage()
    assert with_focus != without_focus
    assert window._sequence_worker is None
    transport.stop(commit=False)
