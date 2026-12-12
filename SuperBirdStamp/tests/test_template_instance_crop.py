"""编辑或切换模板仅更新叠加内容，显式重置才采用模板的输出参数。"""
import pytest
from PIL import Image
from PyQt6.QtTest import QSignalSpy

from birdstamp.export_stage import render_video_frame
from birdstamp.gui import editor_core, editor_template
from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
from birdstamp.gui.editor_utils import path_key
from birdstamp.workspace import read_workspace_json, write_workspace_json
from test_overlay_editor import window
from test_reference_tracking import wait_until


def _assert_settings_preserved(before, after, *changed_keys):
    assert before.keys() == after.keys()
    for key in before.keys() - set(changed_keys):
        assert after[key] == before[key], key


def test_custom_crop_ratio_survives_template_selection_reset_and_restore(window, tmp_path, monkeypatch):
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, '_preview_source_bird_box', lambda self: None)
    path = window.template_dir / '自定义三比二.json'
    editor_template.save_template_payload(path, dict(ratio=1.5, fields=[], center_mode='image'))
    original = path.read_bytes()
    dialog = TemplateManagerDialog(window.template_dir, Image.new('RGB', (600, 400)), initial_template='默认')
    try:
        assert dialog.template_ratio_combo.currentData() == 'no_crop'
        dialog._reload_template_list(path.stem)
        assert dialog.template_ratio_combo.currentData() == 1.5
        assert dialog.template_ratio_combo.currentText() == '3:2'
        count = dialog.template_ratio_combo.count()
        dialog._reload_template_list('默认')
        dialog._reload_template_list(path.stem)
        assert dialog.template_ratio_combo.count() == count
    finally:
        dialog.close()
        dialog.deleteLater()

    window._reload_template_combo(preferred=path.stem)
    window.ratio_combo.setCurrentIndex(window.ratio_combo.findData('no_crop'))
    window.reset_override_btn.click()
    assert window._selected_ratio() == 1.5
    workspace_path = tmp_path / '比例.birdstamp-workspace.json'
    payload = window._collect_workspace_payload(workspace_path)
    payload['editor_state']['current_render_settings']['ratio'] = 1.234567
    window._restore_workspace_payload(payload, workspace_path, mark_as_current_workspace=False, autosave_after_restore=False)
    assert window._selected_ratio() == 1.234567
    assert path.read_bytes() == original


@pytest.mark.parametrize(('legacy_file', 'snapshot', 'expected_name', 'expected_edge'), [
    (True, True, 'default', 800),
    (False, True, 'default', 400),
    (False, False, '默认', 1200),
])
def test_default_template_on_startup_and_legacy_workspace_restore(
    window, tmp_path, legacy_file, snapshot, expected_name, expected_edge,
):
    assert window.template_combo.currentText() == window.current_template_payload['name'] == '默认'
    editor_template.save_template_payload(window.template_dir / '默认.json', dict(
        name='默认', max_long_edge=1200, fields=[]))
    if legacy_file:
        editor_template.save_template_payload(window.template_dir / 'default.json', dict(
            name='default', max_long_edge=800, fields=[]))
    window._reload_template_combo(preferred=None)
    assert window.template_combo.currentText() == '默认'

    path = tmp_path / '旧工作区.birdstamp-workspace.json'
    workspace = window._collect_workspace_payload(path)
    settings = workspace['editor_state']['current_render_settings']
    settings.update(template_name='default', crop_box=[.1, .2, .8, .9])
    if snapshot:
        settings['template_payload'] = dict(name='default', max_long_edge=400, fields=[])
    else:
        settings.pop('template_payload')
    workspace['editor_state']['global_export_settings']['max_long_edge'] = 640
    window._restore_workspace_payload(workspace, path, mark_as_current_workspace=False, autosave_after_restore=False)

    saved = window._build_current_render_settings()
    assert window.template_combo.currentText() == saved['template_name'] == expected_name
    assert saved['max_long_edge'] == 640 and saved['crop_box'] == pytest.approx((.1, .2, .8, .9))
    assert window._resolve_template_payload_for_render(saved)['max_long_edge'] == expected_edge


@pytest.mark.parametrize(('name', 'last_viewed'), [
    ('01-模板', '01-模板'), ('02-模板', '02-模板'), ('01-模板', '02-模板'),
])
def test_edit_template_preserves_photo_crops_in_preview_workspace_and_export(window, monkeypatch, tmp_path, name, last_viewed):
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, '_preview_source_bird_box', lambda self: None)
    for template in ('01-模板', '02-模板'):
        editor_template.save_template_payload(window.template_dir / f'{template}.json', dict(
            name=template, ratio='free', center_mode='image', fields=[], overlays=[], max_long_edge=0,
            crop_padding_top=0, crop_padding_bottom=0, crop_padding_left=0, crop_padding_right=0))
    window._reload_template_combo(preferred=name)
    window.reset_override_btn.click()
    window.max_edge_combo.setCurrentIndex(window._ensure_max_edge_option(256))
    settings = window._build_current_render_settings()
    photos = [tmp_path / '白鹭.png', tmp_path / '翠鸟.png']
    boxes = [(-.125, .125, .625, .875), (.25, .25, .75, .75)]
    for path in photos:
        with Image.new('RGB', (160, 80), '#7890ab') as image:
            image.save(path)
        window._append_photo_path_to_list(path, existing_keys=set(), default_settings=settings)
    for path, box in reversed(list(zip(photos, boxes))):
        window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
        wait_until(lambda: window.current_path == path and window.current_source_image is not None)
        window._on_canvas_crop_box_changed(box)
        assert window._photo_crop_box_for_path(path) == pytest.approx(box)
    padding = window._get_crop_padding_state()
    window.text_scale_slider.setValue(150)
    window.draw_banner_check.setChecked(False)
    before = window._build_current_render_settings()
    if last_viewed != name:
        # 旧工作区的框也可能只存在于 PhotoInfo。
        del window.photo_render_overrides[path_key(photos[0])]['crop_box']
        window._crop_box_override = None
    changes = QSignalSpy(window.template_combo.currentTextChanged)

    def edit_template(dialog):
        assert dialog.template_list.currentItem().text() == dialog.current_template_name == name
        assert dialog.current_payload['name'] == name
        # 模板本身改成不裁切、添加文字，与照片的手动框和画幅不同。
        dialog.template_ratio_combo.setCurrentIndex(dialog.template_ratio_combo.findData('no_crop'))
        dialog._set_tmpl_max_long_edge_value(48)
        dialog.overlay_panel.add('text')
        dialog.overlay_panel.edit('text', '编辑后的模板')
        dialog._reload_template_list(preferred=last_viewed)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(TemplateManagerDialog, 'exec', edit_template)
    window._open_template_manager()

    assert len(changes) == 0
    current = window._build_current_render_settings()
    assert current['template_name'] == name
    assert current['template_payload']['max_long_edge'] == 48
    _assert_settings_preserved(before, current, 'template_payload')
    assert current['crop_box'] == pytest.approx(boxes[0])
    assert window._selected_ratio() == 'free' and window._selected_center_mode() == 'custom'
    assert window._custom_center == pytest.approx(editor_core.box_center(boxes[0]))
    assert window._get_crop_padding_state() == padding
    assert window._photo_crop_box_for_path(photos[0]) == pytest.approx(boxes[0])
    preview_box = editor_core.crop_box_to_source(
        window.preview_overlay_state.crop_effect_box, window.current_source_image.size, window._current_preview_outer_pad())
    assert preview_box == pytest.approx(boxes[0])
    assert window._resolve_template_payload_for_render(current)['overlays'][-1]['text'] == '编辑后的模板'

    jobs = window._build_export_render_jobs(photos, precompute_crop_plans=False)
    workspace = tmp_path / '保留裁剪.birdstamp-workspace.json'
    write_workspace_json(workspace, window._collect_workspace_payload(workspace))
    saved = read_workspace_json(workspace)
    assert saved['editor_state']['global_export_settings']['max_long_edge'] == 256
    for job, entry, path, box in zip(jobs, saved['photos'], photos, boxes, strict=True):
        assert window.photo_render_overrides[path_key(path)]['crop_box'] == pytest.approx(box)
        assert entry['render_settings']['crop_box'] == pytest.approx(box)
        assert job.settings['crop_box'] == pytest.approx(box)
        assert job.settings['max_long_edge'] == 256
        with render_video_frame(job) as rendered:
            assert rendered.size == (round(160 * (box[2] - box[0])), round(80 * (box[3] - box[1])))
    window._restore_workspace_payload(saved, workspace, mark_as_current_workspace=False, autosave_after_restore=False)
    while window._workspace_restore_in_progress():
        window._process_workspace_restore_photo_batch()
    for path, box in reversed(list(zip(photos, boxes))):
        window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
        assert window._crop_box_override == pytest.approx(box)
        assert window._selected_max_long_edge() == 256
    window.reset_override_btn.click()
    assert window._selected_ratio() == 'no_crop' and window._crop_box_override is None
    assert window._selected_max_long_edge() == 48
    job, = window._build_export_render_jobs([photos[0]], precompute_crop_plans=False)
    with render_video_frame(job) as rendered:
        assert rendered.size == (48, 24)
    assert window._photo_crop_box_for_path(photos[1]) == pytest.approx(boxes[1])


def test_template_manager_keeps_settings_prepared_before_adding_photos(window, monkeypatch):
    name = '待用模板'
    editor_template.save_template_payload(window.template_dir / f'{name}.json', dict(
        name=name, ratio='no_crop', max_long_edge=640, overlays=[dict(type='text', text='新布局')]))
    window.ratio_combo.setCurrentIndex(window.ratio_combo.findData('free'))
    window.max_edge_combo.setCurrentIndex(window._ensure_max_edge_option(960))
    before = window._build_current_render_settings()

    def choose_template(dialog):
        assert dialog.template_list.currentItem().text() == before['template_name']
        dialog._reload_template_list(preferred=name)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, 'exec', choose_template)
    window._open_template_manager()
    current = window._build_current_render_settings()
    assert current['template_name'] == name and current['template_payload']['overlays'][0]['text'] == '新布局'
    _assert_settings_preserved(before, current, 'template_name', 'template_payload')
    window.reset_override_btn.click()
    assert window._selected_ratio() == 'no_crop' and window._selected_max_long_edge() == 640


@pytest.mark.parametrize(('global_settings', 'has_photo', 'expected'), [({'max_long_edge': 0}, False, 0), ({}, True, 720)])
def test_workspace_restores_its_own_resize_limit(window, tmp_path, global_settings, has_photo, expected):
    workspace = tmp_path / '输出设置.birdstamp-workspace.json'
    payload = window._collect_workspace_payload(workspace)
    state = payload['editor_state']
    state['global_export_settings'] = global_settings
    # 旧工作区可能只在当前渲染设置中记下输出长边。
    state['current_render_settings']['max_long_edge'] = 720
    if has_photo:
        photo = tmp_path / '旧照片.png'
        with Image.new('RGB', (16, 8), 'white') as image:
            image.save(photo)
        payload['photos'] = [dict(path=str(photo), render_settings=dict(max_long_edge=512))]
    window.max_edge_combo.setCurrentIndex(window._ensure_max_edge_option(960))
    window._restore_workspace_payload(payload, workspace, mark_as_current_workspace=False, autosave_after_restore=False)
    while window._workspace_restore_in_progress():
        window._process_workspace_restore_photo_batch()
    assert window._selected_max_long_edge() == expected


def test_removed_template_keeps_instance_snapshot_until_another_template_is_chosen(window, monkeypatch, tmp_path):
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, '_preview_source_bird_box', lambda self: None)
    template = window.template_dir / '已移除的模板.json'
    editor_template.save_template_payload(template, dict(name=template.stem, ratio='free', center_mode='image'))
    window._reload_template_combo(preferred=template.stem)
    window.reset_override_btn.click()
    photo = tmp_path / '保留快照.png'
    with Image.new('RGB', (160, 80), 'white') as image:
        image.save(photo)
    _, item = window._append_photo_path_to_list(photo, existing_keys=set(),
                                                default_settings=window._build_current_render_settings())
    window.photo_list.setCurrentItem(item)
    wait_until(lambda: window.current_source_image is not None)
    box = (0, 0, 1, 1)
    window._on_canvas_crop_box_changed(box)
    before = window._build_current_render_settings()
    assert before['crop_box'] == pytest.approx(box)

    def remove_template(dialog):
        template.unlink()
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(TemplateManagerDialog, 'exec', remove_template)
    window._open_template_manager()
    current = window._build_current_render_settings()
    assert current['template_name'] == template.stem and current['template_payload'] == before['template_payload']
    assert current['crop_box'] == before['crop_box']
    assert window._photo_crop_box_for_path(photo) == before['crop_box']
    assert template.stem not in window.template_paths
    assert not window.template_combo.model().item(window.template_combo.currentIndex()).isEnabled()

    def reopen(dialog):
        # 只存在于照片快照的模板没有库文件。管理器仍可编辑库里的模板。
        assert dialog.current_template_name == dialog.template_list.item(0).text()
        assert dialog.current_template_name in dialog.template_paths
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(TemplateManagerDialog, 'exec', reopen)
    window.manage_template_btn.click()
    assert window.template_combo.currentText() == template.stem and not template.exists()
    assert window._build_current_render_settings()['template_payload'] == before['template_payload']

    window.reset_override_btn.click()
    assert window._selected_ratio() == 'free' and window._crop_box_override is None
    window._on_canvas_crop_box_changed(box)
    window.template_combo.setCurrentText('默认')
    assert window.photo_render_overrides[path_key(photo)]['template_name'] == '默认'
    assert window._crop_box_override == before['crop_box']
    window.reset_override_btn.click()
    assert window._crop_box_override == window.current_template_payload.get('crop_box')


@pytest.mark.parametrize('max_edge', [0, 96])
def test_template_switch_keeps_instance_settings_until_explicit_reset(window, tmp_path, max_edge):
    name = '新方形模板'
    template = dict(name=name, ratio=1, center_mode='custom', custom_center_x=.6, custom_center_y=.5,
                    crop_box=[.35, 0, .85, 1], crop_padding_top=7, crop_padding_bottom=8,
                    crop_padding_left=9, crop_padding_right=10, crop_padding_fill='#335577',
                    max_long_edge=1024, overlays=[dict(type='text', id='caption', text='新模板文字')])
    editor_template.save_template_payload(window.template_dir / f'{name}.json', template)
    window._reload_template_combo(preferred='默认')
    window.max_edge_combo.setCurrentIndex(window._ensure_max_edge_option(max_edge))
    window.draw_banner_check.setChecked(False)
    initial = window._build_current_render_settings()
    crop_keys = ('ratio', 'center_mode', 'custom_center_x', 'custom_center_y', 'crop_box', 'crop_padding_top',
                 'crop_padding_bottom', 'crop_padding_left', 'crop_padding_right', 'crop_padding_fill')
    crops = {}
    for filename, ratio, center, box in [('白鹭', 'free', 'custom', (-.125, .125, .625, .875)),
                                         ('翠鸟', 1.0, 'custom', (.25, .25, .5, .75)),
                                         ('灰鹤', 'no_crop', 'image', None)]:
        path = tmp_path / f'{filename}.png'
        with Image.new('RGB', (160, 80), 'gray') as image:
            image.save(path)
        cx, cy = editor_core.box_center(box) if box else (None, None)
        settings = dict(initial, ratio=ratio, center_mode=center, crop_box=box, custom_center_x=cx, custom_center_y=cy,
                        crop_padding_top=11, crop_padding_bottom=12, crop_padding_left=13, crop_padding_right=14,
                        crop_padding_fill='#778899', text_scale=1.5, platform_safe_area='douyin',
                        overlay_override=dict(overlays=[dict(type='text', id='old', text='原先的图层')]))
        window._append_photo_path_to_list(path, existing_keys=set(), default_settings=settings)
        crops[path] = {key: settings[key] for key in crop_keys}

    for path, crop in crops.items():
        window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
        wait_until(lambda: window.current_source_image is not None)
        before = window._build_current_render_settings()
        window.template_combo.setCurrentText(name)
        window.render_preview()
        current = window._build_current_render_settings()
        assert current['template_name'] == name and current['template_payload']['overlays'][0]['text'] == '新模板文字'
        assert current['overlay_override'] is None
        _assert_settings_preserved(before, current, 'template_name', 'template_payload', 'overlay_override')
        assert current['max_long_edge'] == max_edge
        assert {key: current[key] for key in crop_keys} == crop
        assert window._photo_crop_box_for_path(path) == crop['crop_box']
        assert {key: window.photo_render_overrides[path_key(path)][key] for key in crop_keys} == crop
        preview_box = window.preview_overlay_state.crop_effect_box
        if crop['crop_box'] is None:
            assert preview_box is None
        else:
            assert editor_core.crop_box_to_source(preview_box, window.current_source_image.size,
                                                  window._current_preview_outer_pad()) == pytest.approx(crop['crop_box'])

    jobs = window._build_export_render_jobs(list(crops), precompute_crop_plans=False)
    sizes = [(96, 48), (40, 40), (96, 48)] if max_edge else [(120, 60), (40, 40), (160, 80)]
    for job, size in zip(jobs, sizes, strict=True):
        with render_video_frame(job) as rendered:
            assert rendered.size == size

    # 别的照片处于选中状态时，模板自身的默认框也可能已被编辑。
    template.update(crop_box=[.4, 0, .9, 1], custom_center_x=.65, max_long_edge=64)
    editor_template.save_template_payload(window.template_dir / f'{name}.json', template)
    workspace = tmp_path / '切换模板.birdstamp-workspace.json'
    write_workspace_json(workspace, window._collect_workspace_payload(workspace))
    window._restore_workspace_payload(read_workspace_json(workspace), workspace, mark_as_current_workspace=False,
                                      autosave_after_restore=False)
    while window._workspace_restore_in_progress():
        window._process_workspace_restore_photo_batch()
    first = next(iter(crops))
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(first))
    assert window._crop_box_override == crops[first]['crop_box']
    assert window._selected_max_long_edge() == max_edge
    window.reset_override_btn.click()
    reset = window._build_current_render_settings()
    assert {key: reset[key] for key in crop_keys} == {key: reset['template_payload'][key] for key in crop_keys}
    assert window._photo_crop_box_for_path(first) == tuple(template['crop_box'])
    assert reset['max_long_edge'] == 64
    for path, crop in crops.items():
        if path != first:
            assert {key: window.photo_render_overrides[path_key(path)][key] for key in crop_keys} == crop
