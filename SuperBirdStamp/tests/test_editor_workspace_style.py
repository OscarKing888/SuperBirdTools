"""工作区主题、原生页签的绘制与输入。"""
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QSignalSpy, QTest

from test_overlay_editor import _APP, window


def tab_pixel(bar, index, *, edge=False):
    rect = bar.tabRect(index)
    point = QPoint(rect.left(), rect.center().y()) if edge else QPoint(rect.center().x(), rect.bottom() - 1)
    image = bar.grab().toImage()
    return image.pixelColor(point * image.devicePixelRatio())


def test_palette_switch_keeps_font_current_page_and_parameters(window):
    original = QPalette(_APP.palette())
    window.resize(1120, 720)
    window.show()
    window.mode_bar.setCurrentIndex(1)
    window.gif_export_panel.fps_combo.setValue(17)
    window.setStyleSheet(window.styleSheet() + '\nQWidget { font-size: 19px; }')
    changes = QSignalSpy(window.mode_bar.currentChanged)
    try:
        for dark in (True, False, True):
            palette = QPalette(original)
            palette.setColor(QPalette.ColorRole.Window, QColor('#202020' if dark else '#eeeeee'))
            _APP.setPalette(palette)
            QTest.qWait(10)
            for widget in (window.centralWidget(), window._photos_section):
                color = widget.palette().color(QPalette.ColorRole.Window)
                assert (color.lightness() < 128) == dark
            assert window._photos_section.header_button.font().pixelSize() == 19
            assert window.export_tabs.currentIndex() == 1 and len(changes) == 0
            assert window.gif_export_panel.fps_combo.value() == 17
            for bar in (window.mode_bar, window.dejitter_view_tabs):
                selected = bar.currentIndex()
                assert bar.isVisible() and bar.rect().contains(bar.tabRect(bar.count() - 1))
                indicator = tab_pixel(bar, selected)
                assert indicator.blue() > indicator.red() + 60
                assert indicator != tab_pixel(bar, (selected + 1) % bar.count())
    finally:
        _APP.setPalette(original)
        _APP.processEvents()


def test_navigation_hover_focus_and_switch_use_the_native_tab_bar(window):
    window.show()
    window.activateWindow()
    bar = window.mode_bar
    changes = QSignalSpy(window.export_tabs.currentChanged)
    window.photo_list._tree_widget.setFocus()
    QTest.mouseMove(bar, bar.tabRect(0).center())
    idle = tab_pixel(bar, 1)
    QTest.mouseMove(bar, bar.tabRect(1).center())
    assert bar.currentIndex() == 0 and tab_pixel(bar, 1) != idle
    bar.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(bar, Qt.Key.Key_Right)
    assert bar.currentIndex() == window.export_tabs.currentIndex() == 1 and len(changes) == 1
    assert tab_pixel(bar, 1, edge=True) == tab_pixel(bar, 1)
    for index in (2, 3, 0):
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
        assert window.export_tabs.currentIndex() == index
    assert len(changes) == 4
