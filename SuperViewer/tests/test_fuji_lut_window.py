"""独立采集面板与 Viewer 菜单的交互回归。"""
import time

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from SuperViewer.tests.test_directory_selection_responsiveness import window, _wait_until
from fuji_lut import window as ui
from fuji_lut import camera


@pytest.fixture(autouse=True)
def no_real_usb(monkeypatch):
    def absent():
        raise camera.Disconnected("离线测试")
    monkeypatch.setattr(camera, "camera", absent)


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
        panel.action.setCurrentIndex(panel.action.findData("probe"))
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


def test_auto_detection_waits_for_start_then_finishes_without_shell(tmp_path, monkeypatch):
    from fuji_lut.batch import Step
    target = tmp_path / ui.TARGET
    target.touch()
    monkeypatch.setattr(ui, "READY", target)
    jobs = []

    def run(job, notify, stopped, directory, on_step=None):
        jobs.append(job)
        if job.action == "probe":
            return {"model": "X-M5", "firmware": "1.30"}
        directory(tmp_path)
        on_step(Step("render", "REALA ACE", "自动切换"))
        on_step(Step("summary", "", "已完成 20/20，个人库已确认 20 种"))
        notify(100, "合成测试")
        return tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        _wait_until(lambda: len(jobs) == 1 and panel.worker is None)
        assert panel.guided and panel.model.currentText() == "X-M5" and panel.raf.text() == str(target)
        assert not panel.guide.timer.isActive() and "1.30" in panel.detected.text()
        assert panel.start.text() == "开始采集" and panel.install.isChecked()
        assert panel.section.isVisible() and panel.model.isHidden()
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert [j.action for j in jobs] == ["probe", "batch"]
        assert jobs[1].source == target and jobs[1].model == "X-M5" and jobs[1].install
        assert "20/20" in panel.headline.text() and "品牌风格" in panel.hint.text()
        assert panel.progress.value() == 100 and panel.start.text() == "完成"
        panel.start.click()
        assert not panel.isVisible()
    finally:
        panel.close()


def test_armed_detection_reconnects_only_matching_body(tmp_path, monkeypatch):
    xt = tmp_path / ui.TARGET
    xt.touch()
    monkeypatch.setattr(ui, "XT5_READY", xt)
    events = iter([camera.Disconnected("未连接"), "X-T5", camera.Disconnected("断开"),
                   "X-M5", "X-T5", tmp_path])
    jobs = []

    def run(job, *args, **kwargs):
        jobs.append(job)
        value = next(events)
        if isinstance(value, Exception):
            raise value
        return {"model": value, "firmware": "4.10"} if job.action == "probe" else value

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert panel.guide.timer.isActive() and panel.stop.isEnabled() and not panel.start.isEnabled()
        panel.guide.timer.start(1)
        _wait_until(lambda: len(jobs) == 3 and panel.worker is None)
        assert panel.guide.timer.isActive() and "重新连接" in panel.headline.text()
        panel.guide.timer.start(1)
        _wait_until(lambda: len(jobs) == 4 and panel.worker is None)
        assert not panel.guide.timer.isActive() and "X-M5" in panel.hint.text()
        assert panel.model.currentText() == "X-T5"
        panel.start.click()
        _wait_until(lambda: len(jobs) == 6 and panel.worker is None)
        assert [j.action for j in jobs] == ["probe", "probe", "batch", "probe", "probe", "batch"]
        assert jobs[-1].resume and jobs[-1].source == xt and jobs[-1].model == "X-T5"
    finally:
        panel.close()


def test_invalid_card_offers_prepare_and_returns_to_batch(tmp_path, monkeypatch):
    from fuji_lut.batch import InvalidChart
    new = tmp_path / "新卡" / ui.TARGET
    old = tmp_path / ui.TARGET
    old.touch()
    monkeypatch.setattr(ui, "XT5_READY", old)
    jobs = []

    def run(job, *args, **kwargs):
        jobs.append(job)
        if job.action == "probe":
            return {"model": "X-T5", "firmware": "3.01"}
        if job.source == old:
            raise InvalidChart("批次不符")
        return new if job.action == "prepare" else tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        _wait_until(lambda: jobs and panel.worker is None)
        assert "跳过 REALA ACE" in panel.hint.text()
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert "批次不符" in panel.hint.text() and panel.raf.isVisible()
        panel.raf.setText(str(tmp_path / "机身样片.RAF"))
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert [job.action for job in jobs] == ["probe", "batch", "prepare", "batch"]
        assert jobs[-1].source == new
    finally:
        panel.close()


def test_wait_stop_and_manual_guide_keyboard(tmp_path, monkeypatch):
    from fuji_lut.batch import Step
    from threading import Event
    target = tmp_path / ui.TARGET
    target.touch()
    monkeypatch.setattr(ui, "XT5_READY", target)
    skipped = Event()
    jobs = []

    def run(job, notify, stopped, directory, on_step=None):
        jobs.append(job)
        if job.action == "probe":
            raise camera.Disconnected("未连接")
        on_step(Step("waiting", "ACROS + R", "保存后自动继续", skipped))
        while not stopped() and not skipped.wait(.02):
            pass
        if skipped.is_set():
            on_step(Step("skipped", "ACROS + R", "手动跳过"))
            on_step(Step("summary", "", "已完成 19/20，跳过 1 种"))
        return tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        panel.stop.click()
        assert not panel.guide.timer.isActive() and panel.action.isEnabled()
        panel.alternate.click()
        panel.alternate.click()
        assert panel.model.isVisible() and panel.jpeg_folder.text() == str(tmp_path)
        assert not panel.guide.timer.isActive()
        panel.start.click()
        _wait_until(lambda: "ACROS + R" in panel.headline.text())
        assert "偏移" in panel.hint.text() and panel.alternate.isEnabled()
        QTest.keyClick(panel.alternate, Qt.Key.Key_Space)
        _wait_until(lambda: panel.worker is None)
        assert skipped.is_set() and panel.start.text() == "补采缺项"
        assert [job.action for job in jobs] == ["probe", "watch"]
    finally:
        panel.close()


def test_wizard_close_cancels_pending_detection_and_late_probe(tmp_path, monkeypatch):
    from threading import Event
    calls = []
    release = Event()

    def delayed(job, *args, **kwargs):
        calls.append(job.action)
        release.wait(2)
        return {"model": "X-T5", "firmware": "4.10"}

    monkeypatch.setattr(ui, "run", delayed)
    panel = ui.CapturePanel()
    panel.output.setText(str(tmp_path))
    panel.show()
    assert panel.guide.timer.isActive()
    panel.action.setCurrentIndex(panel.action.findData("selftest"))
    assert not panel.guide.timer.isActive()
    panel.action.setCurrentIndex(panel.action.findData("wizard"))
    panel.start.click()
    _wait_until(lambda: calls)
    assert not panel.close()
    release.set()
    _wait_until(lambda: panel.worker is None)
    assert not panel.guide.timer.isActive() and not panel.isVisible()
    assert calls == ["probe"]


def test_wizard_small_window_collapse_preserves_controls(tmp_path, monkeypatch):
    xt = tmp_path / ui.TARGET
    xt.touch()
    monkeypatch.setattr(ui, "XT5_READY", xt)
    monkeypatch.setattr(ui, "run", lambda *_: {"model": "X-T5", "firmware": "Ver.4.10"})
    panel = ui.CapturePanel()
    panel.show()
    try:
        _wait_until(lambda: panel.guide.info)
        font = panel.font()
        font.setPointSize(17)
        panel.setFont(font)
        panel.resize(470, 445)
        panel.output.setText(str(tmp_path))
        for _ in range(2):
            for key in (Qt.Key.Key_Space, Qt.Key.Key_Space):
                QTest.keyClick(panel.section.header_button, key)
                QApplication.processEvents()
                assert panel.output.text() == str(tmp_path) and panel.raf.text() == str(xt)
                assert panel.scroll.horizontalScrollBar().maximum() == 0
                assert panel.rect().contains(panel.start.mapTo(panel, panel.start.rect().bottomRight()))
                assert panel.worker is None and not panel.guide.timer.isActive()
    finally:
        panel.close()
