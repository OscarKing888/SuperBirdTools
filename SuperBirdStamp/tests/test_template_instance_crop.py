"""模板管理器返回主窗口时，保留每张照片自己的裁切。"""
import pytest
from PIL import Image
from PyQt6.QtTest import QSignalSpy

from birdstamp.export_stage import render_video_frame
from birdstamp.gui import editor_core, editor_template
from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
from birdstamp.gui.editor_utils import path_key
from birdstamp.workspace import read_workspace_json, write_workspace_json
from test_overlay_editor import window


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
    settings = window._build_current_render_settings()
    photos = [tmp_path / '白鹭.png', tmp_path / '翠鸟.png']
    boxes = [(-.125, .125, .625, .875), (.25, .25, .75, .75)]
    for path in photos:
        with Image.new('RGB', (160, 80), '#7890ab') as image:
            image.save(path)
        window._append_photo_path_to_list(path, existing_keys=set(), default_settings=settings)
    for path, box in reversed(list(zip(photos, boxes))):
        window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
        assert window.current_path == path and window.current_source_image is not None
        window._on_canvas_crop_box_changed(box)
        assert window._photo_crop_box_for_path(path) == pytest.approx(box)
    padding = window._get_crop_padding_state()
    if last_viewed != name:
        # 旧工作区的框也可能只存在于 PhotoInfo。
        del window.photo_render_overrides[path_key(photos[0])]['crop_box']
    changes = QSignalSpy(window.template_combo.currentTextChanged)

    def edit_template(dialog):
        dialog._reload_template_list(preferred=name)
        # 模板本身改成不裁切、添加文字，与照片的手动框和画幅不同。
        dialog.template_ratio_combo.setCurrentIndex(dialog.template_ratio_combo.findData('no_crop'))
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
    for job, entry, path, box in zip(jobs, saved['photos'], photos, boxes, strict=True):
        assert window.photo_render_overrides[path_key(path)]['crop_box'] == pytest.approx(box)
        assert entry['render_settings']['crop_box'] == pytest.approx(box)
        assert job.settings['crop_box'] == pytest.approx(box)
        with render_video_frame(job) as rendered:
            assert rendered.size == (round(160 * (box[2] - box[0])), round(80 * (box[3] - box[1])))
    window._restore_workspace_payload(saved, workspace, mark_as_current_workspace=False, autosave_after_restore=False)
    while window._workspace_restore_in_progress():
        window._process_workspace_restore_photo_batch()
    for path, box in reversed(list(zip(photos, boxes))):
        window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
        assert window._crop_box_override == pytest.approx(box)
    window.reset_override_btn.click()
    assert window._selected_ratio() == 'no_crop' and window._crop_box_override is None
    assert window._photo_crop_box_for_path(photos[1]) == pytest.approx(boxes[1])


def test_removed_template_keeps_instance_snapshot_until_another_template_is_chosen(window, monkeypatch, tmp_path):
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, '_preview_source_bird_box', lambda self: None)
    template = window.template_dir / '已移除的模板.json'
    editor_template.save_template_payload(template, dict(name=template.stem, ratio='free', center_mode='image'))
    window._reload_template_combo(preferred=template.stem)
    photo = tmp_path / '保留快照.png'
    with Image.new('RGB', (160, 80), 'white') as image:
        image.save(photo)
    _, item = window._append_photo_path_to_list(photo, existing_keys=set(),
                                                default_settings=window._build_current_render_settings())
    window.photo_list.setCurrentItem(item)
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

    window.template_combo.setCurrentText('default')
    assert window.photo_render_overrides[path_key(photo)]['template_name'] == 'default'
    assert window._crop_box_override == window.current_template_payload.get('crop_box')
