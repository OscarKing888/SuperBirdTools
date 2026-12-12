"""模板参数热路径：真实 Qt 信号合并，以及不改变来源规则的单帧解析缓存。"""
from contextlib import nullcontext
from time import monotonic

import pytest
from PIL import Image
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtTest import QTest

from test_template_text_scale import _APP
from birdstamp import config
from birdstamp.gui import editor_template as templates, template_context as context
from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
from birdstamp.overlays.model import new_item


def wait_preview(dialog):
    deadline = monotonic() + 3
    while dialog._preview_refresh_timer.isActive() and monotonic() < deadline:
        QTest.qWait(5)
    assert not dialog._preview_refresh_timer.isActive()


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'get_user_data_dir', lambda: tmp_path / 'user')
    monkeypatch.setattr(templates, '_copy_missing_seed_templates', lambda folder: 0)
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, '_preview_source_bird_box', lambda self: None)
    folder = tmp_path / 'templates'
    folder.mkdir()
    for name, ratio in (('a', 'no_crop'), ('b', 1.0)):
        templates.save_template_payload(folder / f'{name}.json', dict(
            name=name, ratio=ratio, fields=[], overlays=[new_item('text')]))
    with Image.new('RGB', (800, 450), '#405060') as source:
        widget = TemplateManagerDialog(folder, source)
    widget.overlay_panel.select(widget.overlay_panel.doc['overlays'][0]['id'])
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


def test_first_preview_allows_picking_layers_and_respects_manual_mode_changes(dialog):
    dialog.show()
    _APP.processEvents()
    session = dialog.overlay_session
    canvas = dialog.preview_label.canvas
    assert dialog.overlay_edit_check.isChecked() and session.active()
    assert not dialog.crop_edit_mode_check.isChecked()

    layer = session.scene.layers[0]
    dialog.overlay_panel.select('')
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=session.to_widget(layer.center).toPoint())
    assert dialog.overlay_panel.selected_id == layer.item['id']
    QTest.keyClick(canvas, Qt.Key.Key_Escape)
    assert dialog.isVisible() and not dialog.overlay_edit_check.isChecked()
    dialog.template_list.setCurrentRow(1)
    assert not session.active() and not dialog.overlay_edit_check.isChecked()

    dialog.overlay_edit_check.click()
    assert session.active()
    dialog.crop_edit_mode_check.click()
    assert canvas.crop_edit_mode() and not dialog.overlay_edit_check.isChecked()
    dialog.overlay_edit_check.click()
    assert session.active() and not canvas.crop_edit_mode()


def test_slider_burst_saves_latest_and_renders_once_with_undo(dialog, monkeypatch):
    calls = []
    original = dialog._refresh_preview
    monkeypatch.setattr(dialog, '_refresh_preview', lambda: (calls.append(True), original())[-1])
    editor = dialog.overlay_panel.widgets['opacity']
    editor.slider.setSliderDown(True)
    for value in range(8000, 2900, -100):
        editor.slider.setSliderPosition(value)
    editor.slider.setSliderDown(False)
    assert calls == []
    assert dialog.overlay_session.scene is None  # 旧参数的几何不能参与命中。
    path = dialog.template_paths[dialog.current_template_name]
    assert templates.load_template_payload(path)['overlays'][0]['opacity'] == 30
    wait_preview(dialog)
    assert len(calls) == 1
    assert dialog.overlay_session.scene.layers[0].item['opacity'] == 30
    dialog.overlay_panel.undo()
    wait_preview(dialog)
    assert dialog.overlay_session.scene.layers[0].item['opacity'] == 100
    dialog.overlay_panel.redo()
    wait_preview(dialog)
    assert dialog.overlay_session.scene.layers[0].item['opacity'] == 30


def test_pending_edit_does_not_replace_next_template(dialog):
    dialog.overlay_panel.edit('text', '刚刚编辑的中文')
    old_path = dialog.template_paths[dialog.current_template_name]
    dialog.template_list.setCurrentRow(1)
    assert not dialog._preview_refresh_timer.isActive()
    assert dialog.current_template_name == 'b'
    assert templates.load_template_payload(old_path)['overlays'][0]['text'] == '刚刚编辑的中文'
    assert dialog.overlay_panel.doc['overlays'][0]['text'] != '刚刚编辑的中文'


@pytest.mark.parametrize('pending_text', [True, False])
def test_immediate_canvas_press_uses_latest_text_geometry(dialog, pending_text):
    from test_overlay_editor import mouse
    from PyQt6.QtCore import QEvent

    dialog.show()
    _APP.processEvents()
    panel, session = dialog.overlay_panel, dialog.overlay_session
    position = session.to_widget(session.selected_layer().center)
    panel.text.setPlainText('立即拖动这段文字')
    if not pending_text:
        panel.flush_text()
        assert session.scene is None and dialog._preview_refresh_timer.isActive()
    # 分别覆盖输入防抖、文字已提交但画面尚未刷新这两个时间窗口。
    assert session.press(mouse(QEvent.Type.MouseButtonPress, position))
    assert session.drag and session.selected_layer().item['text'] == '立即拖动这段文字'
    assert not dialog._preview_refresh_timer.isActive()
    assert session.release(mouse(QEvent.Type.MouseButtonRelease, position))
    saved = templates.load_template_payload(dialog.template_paths['a'])
    assert saved['overlays'][0]['text'] == '立即拖动这段文字'


def test_geometry_toggle_preserves_uncommitted_literal_text(dialog):
    panel = dialog.overlay_panel
    panel.text.setPlainText('展开精确位置前输入')
    panel.advanced_geometry.click()
    assert panel.text.toPlainText() == '展开精确位置前输入'
    panel.advanced_geometry.click()
    panel.flush_text()
    assert panel.selected()['text'] == '展开精确位置前输入'


@pytest.mark.parametrize('operation', ['add', 'duplicate'])
def test_layer_undo_and_redo_restore_selection(dialog, operation):
    panel = dialog.overlay_panel
    original = panel.selected_id
    if operation == 'add':
        panel.add('text')
    else:
        panel.duplicate()
    added = panel.selected_id
    assert added != original
    panel.undo()
    assert panel.selected_id == original and panel.properties.isEnabled()
    panel.redo()
    assert panel.selected_id == added and panel.list.currentRow() == 0
    panel.delete()
    assert not panel.selected_id
    panel.undo()
    assert panel.selected_id == added


@pytest.mark.parametrize('finish', ['close', 'reject', 'accept'])
def test_dialog_exit_flushes_text_and_cancels_pending_render(dialog, finish):
    dialog.overlay_panel.text.setPlainText('退出前最后输入')
    assert dialog.overlay_panel._text_timer.isActive()
    path = dialog.template_paths[dialog.current_template_name]
    getattr(dialog, finish)()
    assert templates.load_template_payload(path)['overlays'][0]['text'] == '退出前最后输入'
    assert not dialog._preview_refresh_timer.isActive()
    assert dialog.overlay_session.scene is None


def test_cached_render_matches_uncached_and_builds_provider_once(tmp_path, monkeypatch):
    metadata = {f'MakerNotes:Unused{i}': str(i) for i in range(300)}
    metadata.update({'EXIF:Model': '相机甲', 'EXIF:ISO': 640, 'EXIF:LensModel': '镜头乙'})
    photo = context.EditorPhotoInfo.from_path(tmp_path / 'photo.jpg', raw_metadata=metadata)
    payload = dict(overlays=[dict(new_item('text', metadata=True), text_source=dict(type='exif', key=key))
                             for key in ('camera_model', 'iso', 'lens_model')])
    calls = []
    original = context.normalize_metadata
    def counted(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(context, 'normalize_metadata', counted)
    results = []
    counts = []
    for scope in (nullcontext, context.template_render_context, context.template_render_context):
        calls.clear()
        with scope(), Image.new('RGB', (800, 450)) as source:
            rendered = templates.render_template_overlay(source, raw_metadata=metadata,
                metadata_context={}, photo_info=photo, template_payload=payload)
            results.append(rendered.tobytes())
            rendered.close()
        counts.append(len(calls))
    assert results[0] == results[1] == results[2]
    assert counts == [3, 1, 1]  # 下一帧重新读取，而非跨帧永久缓存。


def test_render_cache_separates_sidecar_and_full_metadata_and_expires(tmp_path):
    photo = context.PhotoInfo.from_path(tmp_path / 'photo.jpg')
    build = context.ExifTemplateContextProvider._build_context_entries_from_metadata
    full = {'EXIF:Model': '源相机', 'XMP-dc:Title': '原始鸟名'}
    sidecar = {'XMP-dc:Title': '侧车鸟名'}
    with context.template_render_context():
        assert build(photo, full)['camera_model'] == '源相机'
        assert build(photo, sidecar)['bird_species_cn'] == '侧车鸟名'
        assert build(photo, sidecar).get('camera_model', '') == ''
        assert build(photo, full)['bird_species_cn'] == '原始鸟名'
        assert context._normalize_lookup(full)['model'] == '源相机'
        full['EXIF:Model'] = '已修改相机'
        assert context._normalize_lookup(full)['model'] == '已修改相机'
        assert build(photo, full)['camera_model'] == '已修改相机'
    full['XMP-dc:Title'] = '下一帧鸟名'
    with context.template_render_context():
        assert build(photo, full)['bird_species_cn'] == '下一帧鸟名'
    assert context._RENDER_CONTEXT_CACHE.get() is None


def test_render_cache_is_bounded_nested_and_cleans_up_on_error():
    with context.template_render_context():
        outer = context._RENDER_CONTEXT_CACHE.get()
        for i in range(30):
            context._normalize_lookup({'EXIF:ISO': i})
        assert len(outer['lookups']) == 8
        with pytest.raises(RuntimeError), context.template_render_context():
            assert context._RENDER_CONTEXT_CACHE.get() is not outer
            raise RuntimeError('中断渲染')
        assert context._RENDER_CONTEXT_CACHE.get() is outer
    assert context._RENDER_CONTEXT_CACHE.get() is None


def test_lookup_cache_preserves_namespace_insertion_order():
    first = {'Camera:Model': '相机', 'Lens:Model': '镜头'}
    second = dict(reversed(list(first.items())))
    with context.template_render_context():
        assert context.lookup_exif_text('Model', first, {}) == '相机'
        assert context.lookup_exif_text('Model', second, {}) == '镜头'
