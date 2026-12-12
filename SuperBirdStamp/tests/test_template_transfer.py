"""模板 JSON 交换：中文、内嵌素材、同名保护及真实编辑器待输入文字。"""
import pytest
from PIL import Image
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox, QPushButton

from birdstamp import config, workspace
from birdstamp.export_stage import render_video_frame
from birdstamp.gui import editor_template as templates
from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
from birdstamp.overlays.assets import decode_asset, import_image
from birdstamp.overlays.model import document, new_item
from test_overlay_editor import window
from test_overlay_layers import overlay_doc
from test_reference_tracking import wait_until


_APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "get_user_data_dir", lambda: tmp_path / "user")
    monkeypatch.setattr(templates, "_copy_missing_seed_templates", lambda folder: None)


def test_legacy_import_keeps_chinese_and_crop_settings(tmp_path):
    source = tmp_path / "中文模板.json"
    templates.save_template_payload(source, dict(
        name="旧模板", ratio=1.5, center_mode="custom", custom_center_x=0.3,
        crop_padding_left=25, banner_color="#123456",
        fields=[dict(name="中文鸟名", tag="bird", color="#123456")],
    ))
    expected = templates.load_template_payload(source)
    # Windows 编辑器保存的 UTF-8 BOM 也能导入。
    source.write_text(source.read_text(encoding="utf-8"), encoding="utf-8-sig")
    imported = templates.import_template_file(source, tmp_path / "templates")
    expected["name"] = "中文模板"
    assert templates.load_template_payload(imported) == expected
    assert "中文鸟名" in imported.read_text(encoding="utf-8")


def test_overlay_export_import_preserves_embedded_image(tmp_path):
    image_path = tmp_path / "水印.png"
    with Image.new("RGBA", (16, 12), (30, 90, 150, 128)) as image:
        image.save(image_path)
    key, asset = import_image(image_path)
    payload = dict(name="含图模板", ratio="no_crop", overlays=[
        dict(new_item("text"), text="翠鸟与荷花"),
        dict(new_item("image"), asset_id=key),
    ], overlay_assets={key: asset})
    source = tmp_path / "分享.json"
    templates.save_template_payload(source, payload)
    image_path.unlink()
    imported = templates.import_template_file(source, tmp_path / "templates")
    result = templates.load_template_payload(imported)
    expected = templates.load_template_payload(source)
    expected["name"] = "分享"
    assert result == expected
    with decode_asset(key, result["overlay_assets"]) as decoded:
        assert decoded.size == (16, 12)
        assert decoded.getpixel((0, 0)) == (30, 90, 150, 128)


def test_import_same_file_and_case_collisions_never_replace(tmp_path):
    folder = tmp_path / "templates"
    folder.mkdir()
    source = folder / "Bird.json"
    templates.save_template_payload(source, dict(name="Bird", fields=[]))
    before = source.read_bytes()
    (folder / "BIRD_2.JSON").write_text("keep", encoding="utf-8")
    imported = templates.import_template_file(source, folder)
    assert imported.name == "Bird_3.json"
    assert templates.load_template_payload(imported)["name"] == "Bird_3"
    assert source.read_bytes() == before
    assert (folder / "BIRD_2.JSON").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("text", [
    "{", "[]", "{}", '{"name":"其他配置"}', '{"fields":{}}',
    '{"fields":[1]}', '{"overlays":{}}', '{"overlays":[null]}',
    '{"overlays":[],"overlay_version":999}',
    '{"overlays":[],"overlay_assets":[]}',
])
def test_invalid_import_creates_no_template(tmp_path, text):
    source = tmp_path / "无效.json"
    source.write_text(text, encoding="utf-8")
    folder = tmp_path / "templates"
    with pytest.raises(ValueError):
        templates.import_template_file(source, folder)
    assert not folder.exists()


@pytest.mark.parametrize('assets', [{}, {'bad': {'data': 'YWJj'}}])
def test_import_checks_embedded_images_before_writing(tmp_path, assets):
    source = tmp_path / '无效图片.json'
    templates.save_template_payload(source, dict(
        overlays=[dict(new_item('image'), asset_id='bad')], overlay_assets=assets))
    folder = tmp_path / 'templates'
    with pytest.raises(ValueError, match='图像素材'):
        templates.import_template_file(source, folder)
    assert not folder.exists()


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    monkeypatch.setattr(TemplateManagerDialog, "_load_preview_source", lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, "_preview_source_bird_box", lambda self: None)
    folder = tmp_path / "templates"
    templates.save_template_payload(folder / "当前模板.json", dict(
        name="当前模板", ratio="no_crop", overlays=[new_item("text")]))
    with Image.new("RGB", (320, 200), "#405060") as image:
        widget = TemplateManagerDialog(folder, image)
    widget.overlay_panel.select(widget.overlay_panel.doc["overlays"][0]["id"])
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


def select_export(monkeypatch, destination):
    def accept(dialog):
        assert dialog.acceptMode() == QFileDialog.AcceptMode.AcceptSave
        assert dialog.defaultSuffix() == "json"
        assert not dialog.testOption(QFileDialog.Option.DontConfirmOverwrite)
        dialog.selectFile(str(destination))
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QFileDialog, "exec", accept)


def test_crop_header_saves_current_instance_as_reusable_template(window, overlay_doc, tmp_path, monkeypatch):
    name = "相机参数_右侧"
    base = window.template_dir / f"{name}.json"
    templates.save_template_payload(base, dict(name=name, ratio="no_crop", fields=[]))
    original = base.read_bytes()
    window._reload_template_combo(preferred=name)
    window.reset_override_btn.click()
    initial = window._build_current_render_settings()
    paths = [tmp_path / filename for filename in ("白鹭.png", "翠鸟.png")]
    for path in paths:
        with Image.new("RGB", (400, 240), "#7890ab") as image:
            image.save(path)
        window._append_photo_path_to_list(path, existing_keys=set(), default_settings=initial)
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(paths[0]))
    wait_until(lambda: window.current_source_image is not None)
    window.ratio_combo.setCurrentIndex(window.ratio_combo.findData("free"))
    window._on_canvas_crop_box_changed((.15, .2, .85, .9))
    window._set_crop_padding_state(top=3, bottom=9, left=4, right=7, fill="#527496")
    window.max_edge_combo.setCurrentIndex(window._ensure_max_edge_option(320))
    window.text_scale_slider.setValue(145)
    window.platform_safe_area_combo.setCurrentIndex(window.platform_safe_area_combo.findData("douyin"))
    layer_ids = [layer["id"] for layer in overlay_doc["overlays"]]
    overlay_doc["overlay_layouts"] = [dict(id="横排", direction="row", children=layer_ids)]
    panel = window.overlay_panel
    panel.commit(overlay_doc)
    panel.select(layer_ids[-1])
    panel.text.setPlainText("刚输入的白鹭图注")
    assert panel._text_timer.isActive()

    target = window.template_dir / "我的实例.json"
    select_export(monkeypatch, target.with_suffix(""))
    QTest.keyClick(window.save_template_as_btn, Qt.Key.Key_Space)
    saved = templates.load_template_payload(target)
    assert saved["name"] == target.stem and saved["overlays"][-1]["text"] == "刚输入的白鹭图注"
    assert document(saved) == panel.doc
    assert saved["overlay_assets"] == overlay_doc["overlay_assets"] and saved["overlay_layouts"]
    assert window.template_paths[target.stem] == target
    assert window.template_combo.currentText() == name and base.read_bytes() == original
    assert window.current_path == paths[0] and not panel.following
    settings = window._build_current_render_settings()
    keys = ("ratio", "center_mode", "custom_center_x", "custom_center_y", "crop_box", "crop_padding_top",
            "crop_padding_bottom", "crop_padding_left", "crop_padding_right", "crop_padding_fill",
            "max_long_edge", "text_scale", "platform_safe_area")
    assert {key: saved[key] for key in keys} == {key: settings[key] for key in keys}
    source_job, = window._build_export_render_jobs([paths[0]], precompute_crop_plans=False)

    window.photo_list.setCurrentItem(window._find_photo_item_by_path(paths[1]))
    window.template_combo.setCurrentText(target.stem)
    assert window._build_current_render_settings()["crop_box"] is None
    assert window.text_scale_slider.value() == 100 and window.platform_safe_area_combo.currentData() == "off"
    window.reset_override_btn.click()
    job, = window._build_export_render_jobs([paths[1]], precompute_crop_plans=False)
    assert {key: job.settings[key] for key in keys} == {key: saved[key] for key in keys}
    assert document(window._resolve_template_payload_for_render(job.settings)) == document(saved)
    with render_video_frame(source_job) as source, render_video_frame(job) as reused:
        assert reused.size == source.size and reused.tobytes() == source.tobytes()


def test_cancel_or_failed_save_does_not_register_template(window, monkeypatch):
    target = window.template_dir / "未保存.json"
    before = dict(window.template_paths)
    current = window.template_combo.currentText()
    monkeypatch.setattr(QFileDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    window.save_template_as_btn.click()
    assert window.template_paths == before and window.template_combo.currentText() == current

    def fail_write(path, payload):
        raise OSError("写入失败")

    select_export(monkeypatch, target)
    warnings = []
    monkeypatch.setattr(workspace, "atomic_write_json", fail_write)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    window.save_template_as_btn.click()
    assert warnings and str(target) in warnings[0][1]
    assert not target.exists() and window.template_paths == before and window.template_combo.findText(target.stem) < 0
    assert window.template_combo.currentText() == current


def test_dock_save_keeps_followed_legacy_fields_and_external_destination(window, tmp_path, monkeypatch):
    base = window.template_dir / "旧模板.json"
    templates.save_template_payload(base, dict(name=base.stem, fields=[dict(tag="EXIF:Model", name="机身")]))
    window._reload_template_combo(preferred=base.stem)
    path = tmp_path / "白鹭.png"
    with Image.new("RGB", (160, 96)) as image:
        image.save(path)
    window._append_photo_path_to_list(path, existing_keys=set(), default_settings=window._build_current_render_settings())
    window.photo_list.setCurrentItem(window._find_photo_item_by_path(path))
    wait_until(lambda: window.current_source_image is not None)
    window.overlay_editor_button.click()
    assert window.overlay_panel.following
    target = tmp_path / "分享.json"
    select_export(monkeypatch, target)
    save_button = next(b for b in window.overlay_dock.findChildren(QPushButton) if b.text() == "另存模板")
    save_button.click()
    saved = templates.load_template_payload(target)
    assert saved["fields"] == templates.load_template_payload(base)["fields"] and "overlays" not in saved
    assert window.overlay_panel.following and window.template_combo.currentText() == base.stem
    assert target.stem not in window.template_paths and window.template_combo.findText(target.stem) < 0


def test_save_dotted_name_preserves_existing_json(window, tmp_path, monkeypatch):
    selected = tmp_path / "白鹭.v2"
    target = tmp_path / "白鹭.v2.json"
    templates.save_template_payload(target, dict(name="已有模板", fields=[]))
    original = target.read_bytes()
    warnings = []
    select_export(monkeypatch, selected)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    window.save_template_as_btn.click()
    assert warnings and target.name in warnings[0][1] and target.read_bytes() == original


def test_export_button_flushes_pending_text_and_appends_json(dialog, tmp_path, monkeypatch):
    select_export(monkeypatch, tmp_path / "分享")
    dialog.overlay_panel.text.setPlainText("刚刚输入的中文")
    assert dialog.overlay_panel._text_timer.isActive()
    dialog.show()
    dialog.export_template_btn.setFocus()
    QTest.keyClick(dialog.export_template_btn, Qt.Key.Key_Space)
    exported = templates.load_template_payload(tmp_path / "分享.json")
    assert exported["overlays"][0]["text"] == "刚刚输入的中文"
    assert dialog.current_template_name == "当前模板"
    assert dialog.template_list.count() == 1


def test_export_dotted_name_never_overwrites_an_unconfirmed_path(dialog, tmp_path, monkeypatch):
    selected = tmp_path / "白鹭.v2"
    target = tmp_path / "白鹭.v2.json"
    select_export(monkeypatch, selected)
    dialog.export_template_btn.click()
    assert target.is_file() and not selected.exists()
    original = target.read_bytes()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    dialog.overlay_panel.edit("text", "新版")
    dialog.export_template_btn.click()
    assert warnings and target.name in warnings[0] and original == target.read_bytes()


def test_import_button_selects_new_template_and_preserves_pending_edit(dialog, tmp_path, monkeypatch):
    source = tmp_path / "当前模板.json"
    templates.save_template_payload(source, dict(name="内部名称", fields=[]))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), ""))
    dialog.overlay_panel.text.setPlainText("导入前的编辑")
    dialog.import_template_btn.click()
    assert dialog.current_template_name == "当前模板_2"
    assert dialog.template_list.currentItem().text() == "当前模板_2"
    assert dialog.export_template_btn.isEnabled()
    original = templates.load_template_payload(dialog.template_dir / "当前模板.json")
    assert original["overlays"][0]["text"] == "导入前的编辑"


def test_cancel_and_invalid_import_leave_selection_and_files(dialog, tmp_path, monkeypatch):
    before = {p.name: p.read_bytes() for p in dialog.template_dir.iterdir()}
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("", ""))
    monkeypatch.setattr(QFileDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    dialog.import_template_btn.click()
    dialog.export_template_btn.click()
    source = tmp_path / "错误.json"
    source.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), ""))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    dialog.import_template_btn.click()
    assert warnings and warnings[0][0] == "导入模板失败"
    assert dialog.current_template_name == "当前模板"
    assert {p.name: p.read_bytes() for p in dialog.template_dir.iterdir()} == before


def test_failed_export_preserves_existing_destination(dialog, tmp_path, monkeypatch):
    destination = tmp_path / "已有模板.json"
    destination.write_text('{"fields":[]}', encoding="utf-8")
    before = destination.read_bytes()
    select_export(monkeypatch, destination)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    def fail_replace(*args):
        raise OSError("目标文件不可写")
    monkeypatch.setattr(workspace.os, "replace", fail_replace)
    dialog.export_template_btn.click()
    assert destination.read_bytes() == before
    assert warnings and warnings[0][0] == "导出模板失败"
    assert "目标文件不可写" in warnings[0][1]
    assert not list(tmp_path.glob(".*.tmp"))


def test_rename_includes_last_text_and_does_not_recreate_old_file(dialog, monkeypatch):
    before = dialog.template_paths['当前模板']
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('新模板', True))
    dialog.overlay_panel.text.setPlainText('改名前刚刚输入的中文')
    dialog._rename_template()
    assert dialog.current_template_name == '新模板'
    assert not before.exists() and not dialog.overlay_panel._text_timer.isActive()
    saved = templates.load_template_payload(dialog.template_paths['新模板'])
    assert saved['name'] == '新模板'
    assert saved['overlays'][0]['text'] == '改名前刚刚输入的中文'
    dialog.overlay_panel.undo()
    assert dialog.overlay_panel.selected()['text'] == '自定义文本'
    assert not before.exists()


def test_deleted_template_history_does_not_follow_reused_name(dialog, monkeypatch):
    templates.save_template_payload(dialog.template_dir / '其他模板.json', dict(fields=[]))
    dialog._reload_template_list('当前模板')
    dialog.overlay_panel.edit('text', '即将删除')
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    dialog._delete_template()
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('当前模板', True))
    dialog._create_template()
    assert dialog.current_template_name == '当前模板'
    assert not dialog.overlay_panel.undo_button.isEnabled()


def test_layer_name_return_never_starts_another_dialog(dialog, monkeypatch):
    requests = []

    def unexpected_input(*args):
        requests.append(args[1])
        return '', False

    monkeypatch.setattr(QInputDialog, 'getText', unexpected_input)
    dialog.show()
    name = dialog.overlay_panel.widgets['name']
    name.setFocus()
    name.setText('水印图层')
    QTest.keyClick(name, Qt.Key.Key_Return)
    assert not requests
    assert dialog.overlay_panel.selected()['name'] == '水印图层'
    assert not dialog.preview_label.canvas.hasFocus()


@pytest.mark.parametrize('operation', ['_create_template', '_copy_template'])
def test_new_file_failure_preserves_current_editor(dialog, monkeypatch, operation):
    current = dialog.template_paths['当前模板']
    before = current.read_bytes()
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args: ('新模板', True))

    def fail_write(*args):
        raise OSError('不可写')

    monkeypatch.setattr(workspace, 'atomic_write_json', fail_write)
    getattr(dialog, operation)()
    assert warnings and '不可写' in warnings[0]
    assert current.read_bytes() == before and dialog.current_template_name == '当前模板'
    assert list(dialog.template_dir.iterdir()) == [current]


def test_closed_manager_ignores_late_image_import(dialog, overlay_doc):
    panel = dialog.overlay_panel
    path = dialog.template_paths['当前模板']
    before = path.read_bytes()
    request = f'{panel.context}|{panel._context_generation}'
    dialog.reject()
    panel._asset_ready(request, next(iter(overlay_doc['overlay_assets'].items())), None)
    assert path.read_bytes() == before
    assert not dialog.overlay_session.active()


def test_failed_load_keeps_active_template_and_export(dialog, monkeypatch):
    path = dialog.template_dir / '损坏.json'
    path.write_text('{', encoding='utf-8')
    dialog._reload_template_list('当前模板')
    errors = []
    monkeypatch.setattr(QMessageBox, 'critical', lambda *args: errors.append(args[2]))
    dialog.overlay_panel.text.setPlainText('切换前的输入')
    dialog.show()
    _APP.processEvents()
    item = dialog.template_list.findItems('损坏', Qt.MatchFlag.MatchExactly)[0]
    QTest.mouseClick(dialog.template_list.viewport(), Qt.MouseButton.LeftButton,
                     pos=dialog.template_list.visualItemRect(item).center())
    _APP.processEvents()
    assert errors and path.name in errors[0]
    assert dialog.template_list.currentItem().text() == dialog.current_template_name == '当前模板'
    assert dialog.template_list.selectedItems() == [dialog.template_list.currentItem()]
    assert dialog.export_template_btn.isEnabled() and dialog.overlay_panel.selected()['text'] == '切换前的输入'
    assert path.read_text(encoding='utf-8') == '{'


def test_broken_first_template_disables_edits_until_valid_selection(dialog, monkeypatch):
    bad = dialog.template_dir / '损坏.json'
    templates.save_template_payload(bad, dict(overlays=[dict(new_item('image'), asset_id='lost')]))
    errors = []
    monkeypatch.setattr(QMessageBox, 'critical', lambda *args: errors.append(args[2]))
    other = TemplateManagerDialog(dialog.template_dir, dialog.placeholder, initial_template='损坏')
    try:
        assert errors and bad.name in errors[0]
        assert other.current_payload is None and not other.overlay_panel.isEnabled()
        assert not other.export_template_btn.isEnabled()
        other.template_list.setCurrentItem(other.template_list.findItems('当前模板', Qt.MatchFlag.MatchExactly)[0])
        assert other.overlay_panel.isEnabled() and other.export_template_btn.isEnabled()
        assert other.current_template_name == '当前模板'
    finally:
        other.close()
        other.deleteLater()


def test_write_failure_keeps_draft_until_selection_retries_save(dialog, monkeypatch, tmp_path):
    first = dialog.template_paths['当前模板']
    second = dialog.template_dir / '另一份.json'
    templates.save_template_payload(second, dict(fields=[]))
    dialog._reload_template_list('当前模板')
    original = first.read_bytes()
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    replace = workspace.os.replace

    def fail_replace(source, destination):
        if destination == first:
            raise OSError('模板暂时只读')
        return replace(source, destination)

    monkeypatch.setattr(workspace.os, 'replace', fail_replace)
    target = dialog.template_list.findItems('另一份', Qt.MatchFlag.MatchExactly)[0]
    dialog.overlay_panel.text.setPlainText('保存失败也要保留')
    dialog.template_list.setCurrentItem(target)
    assert warnings and first.name in warnings[0] and '模板暂时只读' in warnings[0]
    assert dialog.template_list.currentItem().text() == dialog.current_template_name == first.stem
    assert first.read_bytes() == original and not list(dialog.template_dir.glob('.*.tmp'))
    assert '未保存' in dialog.windowTitle()
    dialog._set_tmpl_max_long_edge_value(512)
    assert first.read_bytes() == original
    rescue = tmp_path / '备份.json'
    select_export(monkeypatch, rescue)
    dialog.export_template_btn.click()
    assert templates.load_template_payload(rescue)['overlays'][0]['text'] == '保存失败也要保留'
    monkeypatch.setattr(workspace.os, 'replace', replace)
    dialog.template_list.setCurrentItem(target)
    assert dialog.current_template_name == second.stem and '未保存' not in dialog.windowTitle()
    saved = templates.load_template_payload(first)
    assert saved['overlays'][0]['text'] == '保存失败也要保留' and saved['max_long_edge'] == 512
    assert 'overlays' not in templates.load_template_payload(second)


def test_persistent_save_failure_needs_explicit_discard_to_close(dialog, monkeypatch):
    path = dialog.template_paths['当前模板']
    before = path.read_bytes()
    dialog.show()
    answers = iter([QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Discard])
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: next(answers))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: None)

    def fail_save(*args):
        raise OSError('磁盘已满')

    with monkeypatch.context() as patch:
        patch.setattr(workspace, 'atomic_write_json', fail_save)
        dialog.overlay_panel.edit('text', '无法保存')
        assert not dialog.close() and dialog.isVisible()
        assert dialog.overlay_panel.selected()['text'] == '无法保存'
        dialog.reject()
        assert not dialog.isVisible()
    assert path.read_bytes() == before
