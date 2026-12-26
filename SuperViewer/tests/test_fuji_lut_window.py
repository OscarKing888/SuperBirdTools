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
def no_real_usb(monkeypatch, tmp_path):
    def absent():
        raise camera.Disconnected("离线测试")
    monkeypatch.setattr(camera, "camera", absent)
    monkeypatch.setattr(ui, "default_chart", lambda model: tmp_path / model / ui.TARGET)


def _card(model="X-T5"):
    target = ui.default_chart(model)
    target.parent.mkdir(exist_ok=True)
    target.touch()
    return target


def test_menu_is_independent_and_reusable(window):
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


def test_small_dark_and_keyboard_preserve_inputs():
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


def test_wait_for_background_session_before_close(monkeypatch):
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
    xt = _card("X-T5")
    xm = _card("X-M5")
    jobs = []

    def run(job, notify, stopped, directory):
        jobs.append(job)
        return {"model": "X-M5", "firmware": "1.30"} if job.action == "probe" else tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    updates = []
    panel.library_changed.connect(lambda: updates.append(jobs[-1].action))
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
        assert updates == ["batch", "finish-batch"]
        panel.model.setCurrentText("X-M5")
        assert panel.raf.text() == "备用卡.RAF" and not panel.jpeg_folder.text()
        panel.action.setCurrentIndex(panel.action.findData("capture"))
        assert panel.film.isVisible() and panel.film.count() == 20 and not panel.resume.isVisible()
    finally:
        panel.close()


@pytest.mark.parametrize("model", ["X-M5", "X-T50", "GFX100 II", "GFX100S II"])
def test_auto_detection_waits_for_start_then_finishes_without_shell(tmp_path, monkeypatch, model):
    from fuji_lut.batch import Step
    target = _card(model)
    jobs = []

    def run(job, notify, stopped, directory, on_step=None):
        jobs.append(job)
        if job.action == "probe":
            return {"model": model, "firmware": "1.30"}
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
        assert panel.guided and panel.model.currentText() == model and panel.raf.text() == str(target)
        assert "跳过 REALA ACE" not in panel.hint.text()
        assert not panel.guide.timer.isActive() and "1.30" in panel.detected.text()
        assert panel.start.text() == "开始采集" and panel.install.isChecked()
        assert panel.section.isVisible() and panel.model.isHidden()
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert [j.action for j in jobs] == ["probe", "batch"]
        assert jobs[1].source == target and jobs[1].model == model and jobs[1].install
        assert "20/20" in panel.headline.text() and "调色 → 风格" in panel.hint.text()
        assert jobs[1].tag and jobs[1].tag in panel.hint.text()
        assert panel.progress.value() == 100 and panel.start.text() == "完成"
        panel.start.click()
        assert not panel.isVisible()
    finally:
        panel.close()


def test_armed_detection_reconnects_only_matching_body(tmp_path, monkeypatch):
    xt = _card()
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


@pytest.mark.parametrize("model,firmware", [("X-T5", "3.01"), ("X-T50", "1.32"), ("GFX100S II", "1.00")])
def test_invalid_card_offers_prepare_and_returns_to_batch(tmp_path, monkeypatch, model, firmware):
    from fuji_lut.batch import InvalidChart
    new = tmp_path / "新卡" / ui.TARGET
    old = _card(model)
    jobs = []

    def run(job, *args, **kwargs):
        jobs.append(job)
        if job.action == "probe":
            return {"model": model, "firmware": firmware}
        if job.source == old:
            raise InvalidChart("批次不符")
        return new if job.action == "prepare" else tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        _wait_until(lambda: jobs and panel.worker is None)
        assert ("跳过 REALA ACE" in panel.hint.text()) == (model == "X-T5")
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert "批次不符" in panel.hint.text() and panel.raf.isVisible()
        if model == "X-T50":
            assert "无镜头拍摄" in panel.hint.text() and "DR100" in panel.hint.text()
        if model.startswith("GFX"):
            assert all(part in panel.hint.text() for part in ("4:3", "16 位", "DR100"))
        panel.raf.setText(str(tmp_path / "机身样片.RAF"))
        panel.start.click()
        _wait_until(lambda: panel.worker is None)
        assert [job.action for job in jobs] == ["probe", "batch", "prepare", "batch"]
        assert jobs[-1].source == new and jobs[-1].model == model
    finally:
        panel.close()


def test_wait_stop_and_manual_guide_keyboard(tmp_path, monkeypatch):
    from fuji_lut.batch import Step
    from threading import Event
    target = _card()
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
        assert panel.model.isVisible() and panel.raf.text() == str(target)
        assert not panel.jpeg_folder.text() and "独立目录" in panel.hint.text()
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
    xt = _card()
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


def test_preconnect_tag_and_reconnect_share_one_group(tmp_path, monkeypatch):
    _card("X-T50")
    jobs = []

    def run(job, *args, **kwargs):
        jobs.append(job)
        if job.action == "probe":
            return {"model": "X-T50", "firmware": "1.30"}
        if sum(j.action == "batch" for j in jobs) == 1:
            raise camera.Disconnected("断线")
        return tmp_path

    monkeypatch.setattr(ui, "run", run)
    panel = ui.CapturePanel()
    panel.show()
    try:
        panel.guide.timer.stop()
        assert panel.batches.edit.isVisible()
        panel.batches.edit.selectAll()
        QTest.keyClicks(panel.batches.edit, "Rental-01")
        panel.start.click()
        _wait_until(lambda: len(jobs) == 2 and panel.worker is None)
        panel.guide.timer.stop()
        panel.guide._detect()
        _wait_until(lambda: len(jobs) == 4 and panel.worker is None)
        assert [j.tag for j in jobs if j.action == "batch"] == ["Rental-01", "Rental-01"]
        assert panel.model.currentText() == "X-T50" and "Rental-01" in panel.hint.text()
    finally:
        panel.close()


def test_history_requires_the_builtin_raf_even_with_a_manifest(tmp_path, monkeypatch):
    from fuji_lut import workflow
    model = "X-T5"
    record = workflow.manifest(workflow.CHARTS / model / workflow.TARGET)
    monkeypatch.setattr(workflow, "CHARTS", tmp_path / "预制卡")
    card = workflow.CHARTS / model / workflow.TARGET
    card.parent.mkdir(parents=True)
    workflow._json(card.with_name("capture.json"), record)
    with pytest.raises(ValueError, match="未找到 X-T5 预制色卡"):
        workflow.load_target(card)
    panel = ui.CapturePanel()
    try:
        panel.action.setCurrentIndex(panel.action.findData("batch"))
        panel.model.setCurrentText(model)
        panel.output.setText(str(tmp_path))
        panel.raf.setText("本机模板.RAF")
        group = panel.batches
        group._history()
        assert not group.menu.actions()[0].isEnabled()
        assert panel.raf.text() == "本机模板.RAF"
        card.touch()
        group._history()
        assert group.menu.actions()[0].isEnabled()
        group.menu.actions()[0].trigger()
        assert panel.raf.text() == str(card)
    finally:
        panel.close()


def test_history_restores_model_card_and_preview_without_mutating_color_page(tmp_path):
    from fuji_lut import tags, workflow
    model = "GFX100S II"
    card = workflow.CHARTS / model / workflow.TARGET
    record = tags.with_batch(workflow.manifest(card), "借机一号")
    tags.remember(tmp_path, card, record, True)
    panel = ui.CapturePanel()
    panel.show()
    try:
        panel.action.setCurrentIndex(panel.action.findData("batch"))
        panel.output.setText(str(tmp_path))
        panel.model.setCurrentText(model)
        group = panel.batches
        group._history()
        group.menu.actions()[-1].trigger()
        assert group.edit.text() == "借机一号" and panel.raf.text() == str(card)
        assert "网卡-PB23" in group.source.text() and "借机一号" in group.example.text()
        assert panel._job("batch").expected_sha == record["chart_sha256"]
        panel.model.setCurrentText("X-T50")
        group.edit.setText("另一台")
        panel.model.setCurrentText(model)
        assert group.edit.text() == "借机一号" and panel._job("batch").expected_sha == record["chart_sha256"]
        panel.jpeg_folder.setText("上批回图")
        group.fresh.click()
        assert group.edit.text() != "借机一号" and panel.raf.text() == str(card)
        assert not panel.jpeg_folder.text() and not panel._job("batch").expected_sha
        panel.raf.setText("模板.RAF")
        assert group.origin.isVisible() and not group.source.isVisible()
        group.origin.setCurrentIndex(group.origin.findData("web"))
        assert panel._job("capture").origin == "web"
    finally:
        panel.close()


def test_style_selector_distinguishes_two_identical_reala_ace_captures(window, tmp_path, monkeypatch):
    from app_common.photo_edit.local_luts import import_local_lut
    from SuperViewer.tests.test_sony_look_panel import _open
    from fuji_lut import tags, workflow, chart

    monkeypatch.setenv("SUPERVIEWER_LUT_LIBRARY_DIR", str(tmp_path / "个人库"))
    card = workflow.manifest(workflow.CHARTS / "X-T50" / workflow.TARGET)
    grid = chart.targets(card["seed"])[0][:chart.NODES]
    labels = {}
    for tag in ("网上参考", "租机A"):
        stem = tags.cube_stem(tags.with_batch(card, tag), workflow.DEFAULT)
        cube = tmp_path / (stem + ".cube")
        chart.write_cube(cube, grid)
        labels[import_local_lut(cube)] = "本地 · " + stem
    assert len(labels) == 2
    section, _, _ = _open(window, tmp_path, monkeypatch, choose=None)
    section.brand.setCurrentIndex(section.brand.findData("x100vi-reala-ace"))
    section.fuji.model.setCurrentText("X-T50")
    for key, name in labels.items():
        index = section.fuji.batch.findData(key)
        assert index >= 0
        section.fuji.batch.setCurrentIndex(index)
        assert section.brand.currentData() == key and "REALA ACE" in section.brand.currentText()
        assert section.brand.itemData(section.brand.currentIndex(), Qt.ItemDataRole.ToolTipRole) == name
        _wait_until(lambda: name in window.preview_panel._preview_note, timeout=12)
