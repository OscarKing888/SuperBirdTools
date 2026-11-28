"""模板编辑窗口的停靠、宽度、跨次恢复与编辑状态。"""
from copy import deepcopy

import pytest
from PyQt6.QtCore import QPoint, QSize, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDockWidget, QStyle

from birdstamp.gui.editor_template_dialog import TemplateManagerDialog
from test_overlay_editor import window
from test_template_preview_format import _APP, dialog


def settle():
    _APP.processEvents()
    QTest.qWait(25)


def show(dialog, width=1500, height=840):
    dialog.resize(width, height)
    dialog.show()
    settle()
    return dialog.panel_workspace


def move_separator(workspace, delta):
    host = workspace.host
    left, right = sorted((workspace.preview_dock, workspace.editor_dock), key=lambda dock: dock.x())
    start = QPoint((left.geometry().right()+right.x())//2, host.height()//2)
    end = start + QPoint(delta, 0)
    QTest.mousePress(host, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(host, end)
    settle()
    QTest.mouseRelease(host, Qt.MouseButton.LeftButton, pos=end)
    settle()


def test_default_order_real_separator_and_unrestricted_preview_width(dialog):
    workspace = show(dialog, 1830, 920)
    preview, editor = workspace.preview_dock, workspace.editor_dock
    nav = workspace.widget(0)
    assert nav.isAncestorOf(dialog.template_list)
    assert preview.isAncestorOf(dialog.preview_label) and editor.isAncestorOf(dialog.overlay_panel)
    assert nav.mapTo(dialog, nav.rect().topRight()).x() < preview.mapTo(dialog, QPoint()).x()
    assert preview.geometry().right() < editor.x() and preview.width() > editor.width()
    for dock in (preview, editor):
        assert dock.allowedAreas() == Qt.DockWidgetArea.AllDockWidgetAreas
        assert dock.features() & QDockWidget.DockWidgetFeature.DockWidgetMovable
        assert dock.features() & QDockWidget.DockWidgetFeature.DockWidgetFloatable
    left, right = preview.width(), editor.width()
    move_separator(workspace, 180)
    assert preview.width() > 1024 and preview.width() == pytest.approx(left+180, abs=2)
    assert editor.width() == pytest.approx(right-180, abs=2)
    move_separator(workspace, -360)
    assert preview.width() == pytest.approx(left-180, abs=2)


def test_drag_title_onto_preview_bottom_docks_the_properties_below_it(dialog):
    workspace = show(dialog, 780, 600)
    preview, editor = workspace.preview_dock, workspace.editor_dock
    start = editor.mapToGlobal(QPoint(32, 9))
    end = preview.mapToGlobal(QPoint(preview.width()//2, preview.height()-12))
    QTest.mousePress(editor, Qt.MouseButton.LeftButton, pos=editor.mapFromGlobal(start))
    for step in range(1, 21):
        point = start+(end-start)*step/20
        QTest.mouseMove(editor, editor.mapFromGlobal(point))
        _APP.processEvents()
    QTest.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=editor.mapFromGlobal(end))
    settle()
    assert not editor.isFloating() and preview.geometry().bottom() < editor.y()
    assert workspace.host.dockWidgetArea(editor) == workspace.host.dockWidgetArea(preview)


def test_reorder_stack_float_and_restore_keep_widgets_and_edit_history(dialog):
    workspace = show(dialog)
    host, preview, editor = workspace.host, workspace.preview_dock, workspace.editor_dock
    panel, canvas = dialog.overlay_panel, dialog.preview_label.canvas
    panel.add('text')
    key = panel.selected_id
    panel.edit('text', '面板停靠测试')
    dialog._refresh_preview()
    payload = deepcopy(dialog.current_payload)
    path = dialog.template_paths[dialog.current_template_name]
    saved = path.read_bytes()
    canvas.set_display_scale_percent(125)

    host.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, editor)
    host.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, preview)
    settle()
    assert editor.geometry().right() < preview.x()
    host.splitDockWidget(editor, preview, Qt.Orientation.Vertical)
    settle()
    assert editor.geometry().bottom() < preview.y()
    host.tabifyDockWidget(preview, editor)
    editor.raise_()
    settle()
    assert editor in host.tabifiedDockWidgets(preview)
    editor.setFloating(True)
    settle()
    assert editor.isWindow() and editor.isVisible()
    assert editor.isAncestorOf(panel)
    editor.close()
    assert not editor.isVisible()
    action = editor.toggleViewAction()
    assert action in dialog.layout_button.menu().actions()
    action.trigger()
    settle()
    assert editor.isVisible() and editor.isFloating()
    dialog.layout_button.menu().actions()[-1].trigger()
    settle()
    assert not editor.isFloating() and preview.geometry().right() < editor.x()
    assert not host.tabifiedDockWidgets(preview)
    assert panel.selected_id == key and dialog.current_payload == payload
    assert canvas is dialog.preview_label.canvas and canvas.current_display_scale_percent() == pytest.approx(125, abs=1)
    assert path.read_bytes() == saved
    panel.undo()
    assert panel.selected()['text'] != '面板停靠测试'
    panel.redo()
    assert panel.selected()['text'] == '面板停靠测试'


@pytest.mark.parametrize('placement', ['widths', 'tabbed', 'floating', 'both_floating', 'hidden'])
def test_reopen_restores_saved_workspace_and_leaves_no_floating_windows(dialog, placement):
    workspace = show(dialog)
    host, preview, editor = workspace.host, workspace.preview_dock, workspace.editor_dock
    if placement == 'tabbed':
        host.tabifyDockWidget(editor, preview)
        preview.raise_()
    elif placement in ('floating', 'both_floating'):
        preview.setFloating(True)
        available = preview.screen().availableGeometry().adjusted(10, 12, -10, -10)
        size = QSize(590, 465).boundedTo(available.size())
        preview.setGeometry(QStyle.alignedRect(Qt.LayoutDirection.LeftToRight, Qt.AlignmentFlag.AlignCenter,
                                               size, available))
        if placement == 'both_floating':
            editor.setFloating(True)
            editor.setGeometry(QStyle.alignedRect(Qt.LayoutDirection.LeftToRight, Qt.AlignmentFlag.AlignBottom
                                                  | Qt.AlignmentFlag.AlignRight, size, available))
    elif placement == 'hidden':
        editor.close()
    else:
        move_separator(workspace, -160)
    settle()
    widths = (preview.width(), editor.width())
    floating_rect = preview.geometry()
    editor_rect = editor.geometry()
    dialog.reject()
    settle()
    assert not preview.isVisible() and not editor.isVisible()
    restored = TemplateManagerDialog(dialog.template_dir, dialog.placeholder, saved_layout=workspace.saved_layout())
    try:
        reopened = show(restored)
        ref, props = reopened.preview_dock, reopened.editor_dock
        assert ref.isFloating() == (placement in ('floating', 'both_floating'))
        assert props.isFloating() == (placement == 'both_floating')
        assert props.isHidden() == (placement == 'hidden')
        if placement == 'tabbed':
            assert props in reopened.host.tabifiedDockWidgets(ref)
        elif placement in ('floating', 'both_floating'):
            assert ref.geometry() == floating_rect and ref.isVisible()
            if placement == 'both_floating':
                assert props.geometry() == editor_rect and props.isVisible()
        elif placement == 'widths':
            assert (ref.width(), props.width()) == pytest.approx(widths, abs=2)
        reopened.reset_layout()
        assert ref.isVisible() and props.isVisible() and not ref.isFloating()
    finally:
        restored.close()
        restored.deleteLater()
        settle()


def test_narrow_preview_wraps_controls_and_keeps_editor_scrollable(dialog):
    workspace = show(dialog, 820, 650)
    preview, editor = workspace.preview_dock, workspace.editor_dock
    workspace.host.resizeDocks([preview, editor], [300, 320], Qt.Orientation.Horizontal)
    settle()
    controls = [dialog.show_crop_effect_check, dialog.crop_effect_alpha_slider, dialog.show_focus_box_check,
                dialog.show_bird_box_check, dialog.preview_grid_combo, dialog.preview_grid_line_width_combo,
                dialog.preview_scale_combo]
    assert len({control.mapTo(preview, QPoint()).y() for control in controls}) > 1
    for control in controls:
        assert control.isVisible()
        assert preview.rect().contains(control.mapTo(preview, control.rect().bottomRight()))
    assert dialog.preview_label.canvas.height() > 80
    assert editor.widget().verticalScrollBar().maximum() > 0


def test_main_window_remembers_layout_across_two_modal_sessions(window, monkeypatch):
    monkeypatch.setattr(TemplateManagerDialog, '_load_preview_source', lambda self: None)
    monkeypatch.setattr(TemplateManagerDialog, '_preview_source_bird_box', lambda self: None)
    snapshots = []
    failures = []
    real_exec = TemplateManagerDialog.exec

    def interact(manager):
        def in_dialog():
            try:
                assert manager.current_template_name == window.template_combo.currentText()
                assert manager.template_list.currentItem().text() == manager.current_template_name
                workspace = manager.panel_workspace
                dock = workspace.preview_dock
                snapshots.append((_APP.activeModalWidget() is manager, dock.isFloating(), dock.isVisible()))
                if len(snapshots) == 1:
                    # Qt 自带的标题栏双击手势，模拟实际从模态管理器浮出预览。
                    QTest.mouseDClick(dock, Qt.MouseButton.LeftButton, pos=QPoint(30, 9))
                    assert dock.isFloating() and dock.isVisible()
                    QTest.mouseClick(manager.show_focus_box_check, Qt.MouseButton.LeftButton)
                    assert not manager.show_focus_box_check.isChecked()
                else:
                    workspace.reset_layout()
            except Exception as exc:
                failures.append(exc)
            finally:
                manager.reject()

        QTimer.singleShot(0, in_dialog)
        return real_exec(manager)

    monkeypatch.setattr(TemplateManagerDialog, 'exec', interact)
    window.template_combo.setCurrentIndex(window.template_combo.count() - 1)
    window.manage_template_btn.click()
    saved = window._load_editor_export_state_value('template_manager_layout')
    assert saved['docks'] and saved['list_width'] > 0
    window.template_combo.setCurrentIndex(0)
    window.manage_template_btn.click()
    assert not failures
    assert snapshots == [(True, False, True), (True, True, True)]
