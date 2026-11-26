"""固定导出入口与停靠叠加面板的交互回归；沿用隔离配置的真实窗口。"""
from time import monotonic

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDockWidget, QScrollArea, QTabWidget
from PIL import Image

from test_overlay_editor import window, _APP
from test_overlay_layers import overlay_doc
from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
from birdstamp.gui.editor_template import save_template_payload, default_template_payload
from birdstamp.gui.overlay_panel import OverlayPanel


def settle():
    for _ in range(4):
        _APP.processEvents()


def wait_until(predicate):
    deadline = monotonic() + 1.0
    while not predicate() and monotonic() < deadline:
        QTest.qWait(1)
    assert predicate()


def test_export_actions_stay_visible_when_scrolled_and_collapsed(window):
    window.resize(1120, 720)
    window.show()
    settle()
    bar = window.export_action_bar
    assert window.overlay_dock.isHidden()
    scroll = window.inspector_scroll
    assert scroll.isAncestorOf(window.image_export_group)
    assert not scroll.isAncestorOf(bar)
    origin = window.export_current_btn.mapTo(window, QPoint())
    mode_position = window.mode_bar.mapTo(window, QPoint())
    for value in (scroll.verticalScrollBar().maximum(), 0):
        scroll.verticalScrollBar().setValue(value)
        settle()
        assert window.export_current_btn.mapTo(window, QPoint()) == origin
        assert window.mode_bar.mapTo(window, QPoint()) == mode_position
    bar.settings_section.set_expanded(True)
    assert window.image_export_group.isVisible()
    window.workspace_splitter.set_panel_visible(2, False)
    assert window.export_current_btn.isVisible()
    for index in range(4):
        window.mode_bar.setCurrentIndex(index)
        assert window.export_tabs.currentIndex() == index
        assert window.mode_bar.isVisible()
        assert window.rect().contains(bar.mapTo(window, bar.rect().bottomRight()))


def test_export_modes_busy_and_video_cancel_use_original_actions(window):
    window.show()
    settle()
    bar = window.export_action_bar
    window._set_selected_export_stage_id('export_gif', save=False)
    assert window.export_batch_btn.text() == '导出 GIF'
    assert window.export_current_btn.isHidden()
    assert window.export_batch_btn.isVisible()
    window._set_image_export_busy(True)
    assert not window.export_batch_btn.isEnabled()
    window._set_image_export_busy(False)
    window._set_selected_export_stage_id('export_video', save=False)
    settle()
    panel = window.video_export_panel
    assert panel.export_button.isVisible()
    assert bar.isAncestorOf(panel.export_button)
    panel.set_busy(True)
    assert panel.cancel_button.isVisible()
    assert not panel.export_button.isVisible()
    window.mode_bar.setCurrentIndex(2)
    assert panel.cancel_button.isVisible() and window.collage.export_button.isVisible()
    cancelled = []
    panel.cancelRequested.connect(lambda: cancelled.append(True))
    panel.cancel_button.click()
    assert cancelled == [True]
    panel.set_busy(False)
    assert not panel.cancel_button.isVisible()
    window.mode_bar.setCurrentIndex(0)
    window._set_selected_export_stage_id('export_image', save=False)
    assert window.export_current_btn.isVisible()

    assert window.export_current_btn.isEnabled()
    window.export_tabs.setCurrentWidget(window.dejitter_page)
    settle()
    assert window.dejitter_export_btn.isVisible()
    assert bar.isAncestorOf(window.dejitter_export_btn)
    assert not window.dejitter_export_btn.isEnabled()  # 尚未分析整组。
    assert not window.export_current_btn.isVisible()
    window.export_tabs.setCurrentIndex(0)
    assert window.export_current_btn.isVisible()

@pytest.mark.parametrize('stage', ['export_png', 'export_gif'])
def test_footer_cancels_photo_list_export_during_preparation(window, tmp_path, monkeypatch, stage):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QFileDialog
    path = tmp_path / '连拍.jpg'
    with Image.new('RGB', (40, 30), 'blue') as source:
        source.save(path)
    window.show()
    window._add_photo_paths([path])
    wait_until(lambda: window.photo_list.topLevelItemCount() == 1 and window.current_path == path)
    window._set_selected_export_stage_id(stage, save=False)
    output = tmp_path / '导出'
    output.mkdir()
    clicked = []

    def cancel():
        clicked.append(window.image_cancel_btn.isVisible() and window.image_cancel_btn.isEnabled())
        window.image_cancel_btn.click()

    def choose(*_args):
        QTimer.singleShot(0, cancel)
        return (str(output / '成片.gif'), '') if stage == 'export_gif' else str(output)

    picker = 'getSaveFileName' if stage == 'export_gif' else 'getExistingDirectory'
    monkeypatch.setattr(QFileDialog, picker, choose)
    window.export_batch_btn.click()
    assert clicked == [True]
    assert '已取消导出' in window.statusBar().currentMessage()
    assert not list(output.iterdir())
    assert window.mode_bar.isEnabled() and window.export_batch_btn.isEnabled()


def test_export_directory_selection_supplies_actual_dialogs(window, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog
    bar = window.export_action_bar
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *_args: str(tmp_path))
    for index, keys in ((0, ('image', 'batch')), (1, ('dejitter',)), (2, ('collage',))):
        window.mode_bar.setCurrentIndex(index)
        bar._choose_directory()
        assert bar.directory.text() == str(tmp_path)
        assert all(getattr(window, f'_{key}_export_last_output_dir') == tmp_path for key in keys)
    window.mode_bar.setCurrentIndex(0)
    window._set_selected_export_stage_id('export_video', save=False)
    bar._choose_directory()
    assert window._suggest_video_output_path('mp4').parent == tmp_path


def test_sidebar_preferences_survive_workspace_switch_restart_and_temporary_compare(window, tmp_path):
    from birdstamp.gui.editor import BirdStampEditorWindow
    from test_workspace_restore_autosave import _finish_close
    window.resize(1120, 720)
    window.show()
    settle()
    splitter = window.workspace_splitter
    splitter.moveSplitter(splitter.handle(2).x() - 38, 2)
    saved_right = splitter.sizes()[2]
    splitter.toggle_panel_for_handle(splitter.handle(2))
    manual = splitter.sizes()
    assert manual[0] and not manual[2]
    splitter.flush_preferences()
    filename = tmp_path / '第一组.birdstamp-workspace.json'
    payload = window._collect_workspace_payload(filename)
    assert 'workspace_sidebars' not in str(payload)
    window.ab_preview.enabled.setChecked(True)
    settle()
    assert splitter.sizes()[0] == 0 and splitter.sizes()[2] == saved_right
    window.ab_preview.enabled.setChecked(False)
    assert splitter.sizes() == manual
    for name in ('第二组', '第一组'):
        window._restore_workspace_payload(payload, tmp_path / f'{name}.birdstamp-workspace.json',
                                          mark_as_current_workspace=False, autosave_after_restore=False)
        wait_until(lambda: not window._workspace_restore_in_progress())
        assert splitter.sizes() == manual
    other = BirdStampEditorWindow()
    try:
        other.resize(1120, 720)
        other.show()
        settle()
        assert other.workspace_splitter.sizes() == manual
        other.workspace_splitter.toggle_panel_for_handle(other.workspace_splitter.handle(2))
        assert other.workspace_splitter.sizes()[2] == saved_right
    finally:
        _finish_close(other)
        other.deleteLater()


@pytest.mark.parametrize("close_method", ["close", "escape"])
@pytest.mark.parametrize("floating", [False, True])
def test_overlay_dock_close_commits_text_and_preserves_history(window, overlay_doc, tmp_path, close_method, floating):
    # 不启动解码或检测，仅使用真实编辑器模型检查浮动/收起的编辑生命周期。
    window.current_path = tmp_path / '中文照片.png'
    window.overlay_panel.setEnabled(True)
    window.overlay_panel.set_document(overlay_doc, 'photo:compact', following=True)
    window.overlay_panel.select(overlay_doc['overlays'][1]['id'])
    window.resize(1120, 720)
    window.show()
    settle()
    window._reveal_overlay_panel()
    settle()
    dialog = window.overlay_dock
    dialog.setFloating(floating)
    settle()
    assert dialog.isVisible() and isinstance(dialog, QDockWidget)
    assert '中文照片.png' in dialog.context_label.text()
    assert dialog.findChild(QScrollArea) is not window.inspector_scroll
    before = window.overlay_panel.doc.copy()
    window.overlay_panel.text.setPlainText('收起时保留的中文')
    assert window.overlay_panel._text_timer.isActive()
    if close_method == "escape":
        _APP.setActiveWindow(dialog if floating else window)
        window.overlay_panel.text.setFocus()
        settle()
        QTest.keyClick(window.overlay_panel.text, Qt.Key.Key_Escape)
    else:
        dialog.close()
    assert dialog.isHidden()
    assert window.overlay_panel.selected()['text'] == '收起时保留的中文'
    assert not window.overlay_panel._text_timer.isActive()
    assert '仅当前照片' in window.overlay_summary.text()
    window._reveal_overlay_panel()
    window.overlay_panel.undo()
    assert window.overlay_panel.doc == before
    assert '跟随模板' in window.overlay_summary.text()


@pytest.mark.parametrize('width', [1120, 1420, 1800])
def test_editor_layers_replace_inspector_and_keep_canvas_geometry(window, overlay_doc, width):
    window.overlay_panel.setEnabled(True)
    window.overlay_panel.set_document(overlay_doc, 'test:size')
    window.overlay_panel.select(overlay_doc['overlays'][1]['id'])
    window.resize(width, 900)
    window.show()
    settle()
    size = window.size()
    canvas = window.preview_label.canvas
    before = canvas.rect().translated(canvas.mapTo(window, QPoint()))
    window._reveal_overlay_panel()
    settle()
    dock = window.overlay_dock
    preview = window.preview_pages
    assert dock.isVisible() and not dock.isFloating()
    assert dock.host.dockWidgetArea(dock) == Qt.DockWidgetArea.RightDockWidgetArea
    assert window.inspector_pages.currentWidget() is dock.host
    assert dock.mapTo(window, QPoint()).x() > preview.mapTo(window, preview.rect().topRight()).x()
    assert canvas.rect().translated(canvas.mapTo(window, QPoint())) == before
    assert window.size() == size
    assert dock.scroll.horizontalScrollBar().maximum() == 0
    panel = window.overlay_panel
    for control in (panel.add_button, panel.duplicate_button, panel.delete_button,
                    panel.undo_button, panel.redo_button, panel.edit_button):
        rect = control.rect().translated(control.mapTo(dock.scroll.viewport(), QPoint()))
        assert rect.left() >= 0 and rect.right() < dock.scroll.viewport().width()
    assert window.preview_label.width() >= 280
    assert window.export_current_btn.isVisible()
    dock.close()
    settle()
    assert canvas.rect().translated(canvas.mapTo(window, QPoint())) == before
    assert window.inspector_pages.currentWidget() is window.inspector_scroll
    assert window.export_current_btn.isVisible()


def test_float_redock_and_reopen_keep_width_and_document(window, overlay_doc):
    window.resize(1800, 900)
    window.overlay_panel.setEnabled(True)
    window.overlay_panel.set_document(overlay_doc, 'test:dock')
    window.show()
    window._reveal_overlay_panel()
    settle()
    dock = window.overlay_dock
    window.workspace_splitter.setSizes([240, 1060, 450])
    settle()
    dock_width = dock.width()
    dock.float_button.click()
    settle()
    assert dock.isFloating()
    assert dock.screen().availableGeometry().contains(dock.frameGeometry())
    assert dock.float_button.text() == '停靠'
    dock.close()
    window._reveal_overlay_panel()
    settle()
    assert dock.isFloating()  # 本次会话保留用户选择，重新打开不强行停靠。
    dock.float_button.click()
    settle()
    assert not dock.isFloating()
    assert abs(dock.width() - dock_width) <= 4
    assert window.overlay_panel.doc == overlay_doc
    dock.close()
    window._reveal_overlay_panel()
    settle()
    assert not dock.isFloating()
    assert abs(dock.width() - dock_width) <= 4


def test_template_and_photo_share_parallel_property_groups(window, overlay_doc, tmp_path, monkeypatch):
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    folder = tmp_path / 'templates'
    folder.mkdir()
    save_template_payload(folder / 'test.json', default_template_payload())
    manager = TemplateManagerDialog(folder, Image.new('RGB', (800, 450)))
    try:
        assert type(manager.overlay_panel) is type(window.overlay_panel) is OverlayPanel
        for panel in (manager.overlay_panel, window.overlay_panel):
            panel.set_document(overlay_doc, 'test:parallel')
            panel.select(overlay_doc['overlays'][1]['id'])
            assert not panel.findChildren(QTabWidget)
            groups = [panel.property_groups[name] for name in ('内容', '布局', '效果')]
            layout = groups[0].parentWidget().layout()
            assert [layout.itemAt(i).widget() for i in range(3)] == groups
            assert all(not group.isHidden() for group in groups)
            assert panel.list.minimumHeight() == panel.list.maximumHeight() == 280
            panel.select(overlay_doc['overlays'][0]['id'])
            assert panel.property_groups['效果'].isHidden()
    finally:
        manager.close()
        manager.deleteLater()
        settle()


def test_focus_content_reveals_both_scroll_axes(window, overlay_doc):
    window.resize(1120, 720)
    panel = window.overlay_panel
    panel.setEnabled(True)
    panel.set_document(overlay_doc, 'test:focus')
    panel.select(overlay_doc['overlays'][1]['id'])
    window.show()
    window._reveal_overlay_panel()
    settle()
    horizontal = panel.property_scroll.horizontalScrollBar()
    assert horizontal.maximum() > 0
    horizontal.setValue(horizontal.maximum())
    window.overlay_dock.scroll.verticalScrollBar().setValue(0)
    panel.focus_content()
    settle()
    for scroll in (panel.property_scroll, window.overlay_dock.scroll):
        assert scroll.viewport().rect().contains(panel.text.mapTo(scroll.viewport(), panel.text.rect().center()))
    # 横向分组完整承载属性高度，不创建第二套纵向滚动。
    assert panel.property_scroll.verticalScrollBar().maximum() == 0


def test_property_height_tracks_layer_type_and_expanded_geometry(window, overlay_doc):
    panel = window.overlay_panel
    panel.setEnabled(True)
    panel.set_document(overlay_doc, 'test:height')
    window.resize(1420, 900)
    window.show()
    window._reveal_overlay_panel()
    for index in (1, 0, 1):
        panel.select(overlay_doc['overlays'][index]['id'])
        for expanded in (True, False):
            panel.advanced_geometry.setChecked(expanded)
            settle()
            scroll = panel.property_scroll
            assert scroll.verticalScrollBar().maximum() == 0
            assert scroll.widget().height() <= scroll.viewport().height()
            assert panel.properties.rect().contains(
                scroll.rect().translated(scroll.mapTo(panel.properties, QPoint())))
            layout = panel.layout()
            property_index = layout.indexOf(panel.properties)
            following = layout.itemAt(property_index + 1).widget()
            assert following.y() > panel.properties.geometry().bottom()


def test_stage_folding_survives_reorder_and_keeps_parameters(window):
    from birdstamp.gui.editor_collapsible import CollapsibleSection

    window.show()
    settle()
    groups = window._pipeline_stage_option_groups
    assert all(isinstance(group, CollapsibleSection) for group in groups.values())
    before = window._current_pipeline_stage_enabled_map()
    value = window.max_edge_combo.currentData()
    resize = groups['resize_limit']
    resize.header_button.setFocus()
    QTest.keyClick(resize.header_button, Qt.Key.Key_Space)
    assert not resize.is_expanded()
    assert not window.max_edge_combo.isVisible()
    order = list(window._current_pipeline_stage_order())
    order[1], order[2] = order[2], order[1]
    window._set_pipeline_stage_order(order, save=False, mark_dirty=False)
    settle()
    assert not resize.is_expanded()
    assert resize.title().startswith('3.')
    assert window._current_pipeline_stage_enabled_map() == before
    resize.header_button.click()
    settle()
    assert window.max_edge_combo.isVisible()
    assert window.max_edge_combo.currentData() == value


@pytest.mark.parametrize('stage', ['export_image', 'export_gif', 'export_video'])
def test_footer_settings_collapse_preserves_values_and_bounds(window, stage):
    window.resize(1120, 720)
    window.show()
    window._set_selected_export_stage_id(stage, save=False)
    bar = window.export_action_bar
    window.gif_export_panel.fps_combo.setValue(17)
    window.video_export_panel.fps_combo.setCurrentText('24')
    settle()
    footer = bar.geometry()
    for _ in range(3):
        bar.settings_section.set_expanded(True)
        settle()
        assert window.inspector_scroll.isAncestorOf(window.image_export_group)
        assert window.inspector_scroll.isAncestorOf(window.video_export_panel)
        bar.settings_section.header_button.setFocus()
        QTest.keyClick(bar.settings_section.header_button, Qt.Key.Key_Space)
        settle()
        assert not bar.settings_section.is_expanded()
        assert bar.geometry() == footer
        assert bar.actions.isVisible()
    assert window.gif_export_panel.fps_combo.value() == 17
    assert window.video_export_panel.fps_combo.currentText() == '24'
    window.mode_bar.setCurrentIndex(1)
    bar.settings_section.set_expanded(True)
    assert window.dejitter_export_group.isVisible()
    assert bar.isAncestorOf(window.dejitter_preprocess_btn)


@pytest.mark.parametrize('font_px', [13, 17])
def test_video_settings_scroll_and_cancel_stays_reachable(window, font_px):
    window.resize(1120, 720)
    window.setStyleSheet(window.styleSheet().replace('font-size: 13px;', f'font-size: {font_px}px;'))
    window.show()
    window._set_selected_export_stage_id('export_video', save=False)
    panel = window.video_export_panel
    panel.repeat_editor.set_values([12] * 16)
    window.export_action_bar.settings_section.set_expanded(True)
    panel.set_busy(True)
    settle()
    scroll = window.inspector_scroll
    assert scroll.verticalScrollBar().maximum() > 0
    for row in (panel.fps_combo, panel.repeat_editor.rows[-1][0], panel.crf_spin):
        scroll.ensureWidgetVisible(row)
        settle()
        assert scroll.viewport().rect().contains(row.mapTo(scroll.viewport(), row.rect().center()))
        assert panel.cancel_button.isVisible()
        assert window.rect().contains(panel.cancel_button.mapTo(window, panel.cancel_button.rect().bottomRight()))
    assert panel.repeat_editor.values() == [12] * 16
