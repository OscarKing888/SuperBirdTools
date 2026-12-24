"""独立采集面板与 Viewer 菜单的交互回归。"""
import time

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from fuji_lut import window as ui


def test_menu_is_independent_and_reusable(window, tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "READY", tmp_path / "unavailable")
    tabs = window.image_info_tabs
    before = tabs.currentWidget()
    menu = next(a.menu() for a in window.menuBar().actions() if a.text() == "工具")
    action = next(a for a in menu.actions() if "3D LUT" in a.text())
    action.trigger()
    panel = window._fuji_lut_panel
    assert panel.isVisible() and not panel.isModal()
    panel.action.setCurrentIndex(panel.action.findData("capture"))
    panel.raf.setText("我的色卡.RAF")
    panel.close()
    action.trigger()
    assert window._fuji_lut_panel is panel and panel.raf.text() == "我的色卡.RAF"
    assert tabs.currentWidget() is before


def test_small_dark_and_keyboard_preserve_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "READY", tmp_path / "unused")
    panel = ui.CapturePanel()
    panel.show()
    try:
        panel.action.setCurrentIndex(panel.action.findData("finish"))
        panel.film.setCurrentIndex(1)
        panel.raf.setText("中文 目录/SBT00001.RAF")
        panel.jpeg.setText("显影.JPG")
        for dark, width, size in [(False, 690, 13), (True, 470, 17)]:
            palette = panel.palette()
            if dark:
                palette.setColor(QPalette.ColorRole.Window, QColor("#202020"))
                palette.setColor(QPalette.ColorRole.WindowText, QColor("#ffffff"))
            panel.setPalette(palette)
            f = panel.font()
            f.setPointSize(size)
            panel.setFont(f)
            panel.resize(width, 448)
            QApplication.processEvents()
            for _ in range(2):
                QTest.keyClick(panel.section.header_button, Qt.Key.Key_Space)
                QApplication.processEvents()
                assert not panel.section.body.isVisible()
                QTest.keyClick(panel.section.header_button, Qt.Key.Key_Space)
                QApplication.processEvents()
                assert panel.section.body.isVisible()
            assert panel.rect().contains(panel.start.mapTo(panel, panel.start.rect().bottomRight()))
            assert panel.start.width() >= panel.start.minimumSizeHint().width()
            assert panel.raf.text() == "中文 目录/SBT00001.RAF" and panel.jpeg.text() == "显影.JPG"
            assert panel.film.currentIndex() == 1
            assert panel.raf.width() > 60
            panel.action.setCurrentIndex(panel.action.findData("probe"))
            assert not panel.section.isVisible()
            panel.action.setCurrentIndex(panel.action.findData("finish"))
    finally:
        panel.close()


def test_wait_for_background_session_before_close(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "READY", tmp_path / "unused")

    def busy(job, notify, stopped, directory):
        notify(40, "模拟接收")
        while not stopped():
            time.sleep(.003)
        raise InterruptedError("已停止")

    monkeypatch.setattr(ui, "run", busy)
    panel = ui.CapturePanel()
    panel.show()
    panel.start.click()
    _wait_until(lambda: panel.progress.value() == 40)
    assert not panel.start.isEnabled() and panel.stop.isEnabled()
    assert not panel.close()
    _wait_until(lambda: panel.worker is None)
    assert not panel.isVisible() and panel.start.isEnabled()


def test_viewer_waits_for_capture_panel(window, monkeypatch):
    def busy(job, notify, stopped, directory):
        notify(57, "USB")
        while not stopped():
            time.sleep(.003)

    monkeypatch.setattr(ui, "run", busy)
    window._open_fuji_lut()
    panel = window._fuji_lut_panel
    panel.start.click()
    _wait_until(lambda: panel.progress.value() == 57)
    assert not window.close()
    _wait_until(lambda: window._shutdown_finalized)
    assert panel.worker is None


def test_probe_selects_matching_chart_and_batch_keeps_model_inputs(tmp_path, monkeypatch):
    xt = tmp_path / "X-T5" / ui.TARGET
    xm = tmp_path / "X-M5" / ui.TARGET
    for path in (xt, xm):
        path.parent.mkdir()
        path.touch()
    monkeypatch.setattr(ui, "XT5_READY", xt)
    monkeypatch.setattr(ui, "READY", xm)
    jobs = []

    def run(job, notify, stopped, directory):
        jobs.append(job)
        return {"model": "X-M5", "firmware": "1.30"} if job.action == "probe" else tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        assert panel.model.currentText() == "X-T5" and panel.raf.text() == str(xt)
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert panel.model.currentText() == "X-M5" and panel.raf.text() == str(xm)
        assert panel.action.currentData() == "batch" and not panel.film.isVisible()
        assert panel.install.isChecked() and panel.resume.isChecked()
        assert panel.resume.isVisible() and panel.install.isVisible()
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert jobs[-1].source == xm and jobs[-1].install and jobs[-1].model == "X-M5"
        panel.raf.setText("备用卡.RAF")
        panel.model.setCurrentText("X-T5")
        assert panel.raf.text() == str(xt)
        panel.action.setCurrentIndex(panel.action.findData("finish-batch"))
        assert panel.jpeg_folder.isVisible() and not panel.jpeg.isVisible()
        panel.jpeg_folder.setText(str(tmp_path))
        panel.resume.setChecked(False)
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert not jobs[-1].resume and jobs[-1].jpeg == tmp_path and jobs[-1].source == xt
        panel.model.setCurrentText("X-M5")
        assert panel.raf.text() == "备用卡.RAF" and not panel.jpeg_folder.text()
        panel.action.setCurrentIndex(panel.action.findData("capture"))
        assert panel.film.isVisible() and panel.film.count() == 20 and not panel.resume.isVisible()
    finally:
        panel.close()
